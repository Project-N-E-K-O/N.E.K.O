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

"""``AcpRuntime``: task agent sessions that run in an agent driven over ACP v1.

It satisfies ``nekopower.runtime.core.AgentRuntime`` and sends the events of
``nekopower.runtime.protocol``, so a host uses it where it uses the built-in
runtime. The steps one agent takes in its own way are methods a subclass
overrides; dsh's driver (``nekopower.dsh.driver``) is one such subclass, and
the defaults are what any agent of the catalog (``catalog.py``) is driven
with. What a host can count on, and where an agent makes it differ:

* **A process holds the sessions of one kind**, started by the first
  ``start`` and ended when they have all been idle for a while
  (``ACP_IDLE_EXIT_SECONDS``), which closes them (``ended`` / ``closed``).
  A kind that cannot hold more than one session in a process
  (``Kind.sessions_per_process``) gets a process for each. Each account
  registered for the kind (``account_book.py``) has processes of its own,
  as its directory and its key are given to a process.
* **A session's id in the agent is the agent's own.** The driver keeps the
  pair in the session directory (``NOTE_FILE``) and takes the session up
  from it: with ``session/resume`` where the agent has it, else with
  ``session/load``, whose replay of the history is not told again; else it
  begins anew.
* **Text cannot be put into a turn that is under way.** ``steer`` and
  ``follow_up`` both wait for the turn to end and are then sent as the next
  one, without an ``ended`` in between.
* **Permissions are the host's**: what the agent asks about is classified by
  the call's ``kind`` and ``locations`` (``permissions.py``) and put to the
  host's ``decide_permission``. What the agent does without asking is not
  seen before it is done. Each kind is started in its most careful mode
  (``Kind.cautious``).
* **The host's tools** (``report``, ``note_lesson``, ``web_search``) are
  handed over as an MCP server, over HTTP where the agent takes that and
  through ``bridge.py`` otherwise. A call that takes longer than the kind
  allows one (``Kind.tool_call_seconds``) is answered that it goes on, and
  its result is sent as a message of its own once it is done. Where the
  session was stopped by then, or its turn went wrong, or its process went,
  the result sets nothing going: it is kept (``AcpSession.owed``, and in the
  note) and goes with the next text the host sends.
* **What the host tells a session** is the head of its first message
  (``config/prompts/prompts_nekopower_acp.py``), as with dsh.
* **Usage**: the agent's model requests are made on its own account. Where
  it says how full its context is, that is told (``context``). The tokens
  of a commission cannot be limited; how long it is at work and how many
  messages it is sent are (``limits.py``), and the user is asked when
  either reaches the limit. What it took is told after each turn
  (``work``), and kept by the host, not here: it is of the commission, in
  whatever session.
* ``redirect``, ``ask_ephemeral``, ``fork`` and ``compact`` are refused, as
  in dsh.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from config.prompts.prompts_nekopower_partners import PARTNER_TOOL_SCHEMAS
from nekopower.acp.accounts import HOST as _HOST_ACCOUNT
from nekopower.acp.accounts import OWN as _OWN_ACCOUNT
from nekopower.acp.accounts import AccountRefused
from nekopower.acp.connection import METHOD_NOT_FOUND, AcpClosed, AcpConnection, AcpError
from nekopower.acp.errors import AcpSessionUnread, AcpUnavailable
from nekopower.acp.permissions import CallFacts, calls_in_code, given_to, host_name_of, unsaid
from nekopower.acp.standing import AUTH_REQUIRED as _AUTH_REQUIRED
from nekopower.acp.standing import (
    AUTH_STATUS,
    QUOTA_STATUS,
    QUOTA_UPDATE,
    STATE_NEEDS_LOGIN,
    back_at,
    quota_gone,
    read_auth,
    read_quota,
)
from nekopower.runtime import protocol
from nekopower.runtime.host import HostBridge, NoHost
from nekopower.runtime.protocol import EventSink
from nekopower.runtime.reported import after, together
from nekopower.runtime_drivers import spending_of
from utils.asyncio_executor import to_thread_through_cancellation

if TYPE_CHECKING:
    from nekopower.acp.account_book import AccountBook
    from nekopower.acp.catalog import Kind
    from nekopower.acp.handshake import Negotiated
    from nekopower.acp.limits import Measure, WorkMeter

logger = logging.getLogger(__name__)

_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603
_RESOURCE_NOT_FOUND = -32002
# How long an agent that opens a session though nobody is signed in may take to say whether someone is.
_SIGNED_IN_SECONDS = 15.0
# How long one that refused a turn for want of quota may take to say when there is some again.
_BACK_AT_SECONDS = 10.0
_IDLE_POLL_SECONDS = 1.0
# How long ``shutdown`` lets sessions on their way in finish starting before it gives them up.
_SHUTDOWN_OPENING_WAIT_SECONDS = 5.0
# Why a process cannot be started for a registered account, by the code the book refuses it with.
_ACCOUNT_REFUSED = {
    "account_gone": "it was removed",
    "account_needs_login": "nobody is signed in to it, or somebody else is",
}
# How finely it is told how full a context is while a turn is under way: in hundredths of it (``_tell_context``).
_CONTEXT_STEPS = 100
# Where a session directory notes which session of the agent is its own.
NOTE_FILE = "acp-session.json"
# The host's tools an agent of another maker is handed (design ``02``, section 6.2).
OFFERED_TOOLS = frozenset({"report", "note_lesson", "web_search"})
# Those, and the ones a session with partners asks them in with.
OWN_TOOLS = OFFERED_TOOLS | PARTNER_TOOL_SCHEMAS.keys()


@dataclass(frozen=True, slots=True)
class AcpLaunch:
    """How to start an agent's process: what is run, and what is added to its environment."""

    argv: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=dict)
    # Variables of the host's environment the process is not given.
    unset: tuple[str, ...] = ()
    # The version of the program found, for the note of a session.
    version: str = ""
    # Where that program is.
    path: str = ""
    # What stands between the process and the driver, for an agent that does not speak ACP itself (``AcpConnection.open``).
    through: Callable[[Any], None] | None = None
    # What goes into the kind's settings besides, for this program of it.
    settings: Mapping[str, Any] = field(default_factory=dict)


# Returns how to start the agent; raises ``AcpUnavailable`` when it cannot be. Blocking.
LaunchProvider = Callable[[], Any]


@dataclass(frozen=True, slots=True)
class OwnProcess:
    """The key of a process that holds one session only, started in that session's working directory."""

    session_id: str
    workdir: str
    # The registered account it works with; empty: the sign-in the user had there already.
    account: str = ""


@dataclass(frozen=True, slots=True)
class AccountProcess:
    """The key of the process the sessions of one registered account share; those of the user's own sign-in share ``SHARED``."""

    account: str


# The key of the process every session shares that works with no registered account.
SHARED = "shared"


@dataclass(frozen=True, slots=True)
class Timeouts:
    """How long the steps of a process may take, read anew each time they are used."""

    ready: float
    request: float
    close: float
    idle_exit: float
    stderr_lines_kept: int


@dataclass(slots=True)
class LaunchPlan:
    """What a process is started with, worked out before it is started."""

    argv: list[str]
    cwd: str
    env: Mapping[str, str]
    # What a subclass worked out on the way and wants back once the process is there.
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, kw_only=True)
class AcpProcess:
    """One agent process and the sessions it holds."""

    key: Hashable
    connection: AcpConnection
    sessions: dict[str, "AcpSession"] = field(default_factory=dict)
    # The agent's session id -> session.
    by_agent_id: dict[str, "AcpSession"] = field(default_factory=dict)
    # No new session is given to it: it is being ended, or has gone.
    retiring: bool = False
    # How many sessions it may hold that are no session of ours: it has no command to close one,
    # closing one failed, or is not answered yet (``_hold_process``). While there is one, no new
    # session is given to it, since taking that one up again in it would find it there still;
    # one that holds sessions that way for good is ended once the others it has are closed.
    holding: int = 0
    idle_since: float | None = None
    watcher: asyncio.Task[None] | None = None
    # What is used of the agent, from its answer to ``initialize``; None for a subclass that reads it itself.
    agent: "Negotiated | None" = None
    # It said nobody is signed in: one that is started once somebody is does not have to notice that.
    signed_out: bool = False
    # What it was started with; None for a subclass that has no use for it.
    launch: AcpLaunch | None = None
    # What it shows the host's forwarder, where it uses the model the user set up with the host.
    forwards: str = ""

    @property
    def unreleased(self) -> bool:
        """Whether it may hold a session that is none of ours (``holding``)."""
        return self.holding > 0


class _Given(str):
    """A text a session was given, and which one it is, counted from 1 in the order they were given."""

    number: int
    human: bool
    images: tuple[Any, ...] = ()
    # It opens a commission (``prompt(opening=True)``).
    opening: bool = False
    # The sender's own number for it (``PromptCommand.serial``).
    serial: int | None = None

    def __new__(cls, text: str, number: int, human: bool = True) -> "_Given":
        made = super().__new__(cls, text)
        made.number = number
        made.human = human
        return made


def _untold(report: Any) -> dict[str, Any] | None:
    """Return what is kept of a report that is told later (``together``), as it is noted; None where there is none, or it cannot be read."""
    if not isinstance(report, dict):
        return None
    texts = {key: report[key] for key in ("summary", "details", "delivery") if isinstance(report.get(key), str)}
    artifacts = [item for item in _listed(report.get("artifacts")) if isinstance(item, str)]
    return {**texts, **({"artifacts": artifacts} if artifacts else {})} or None


# How many turns that go wrong a late result is sent whole with (``_to_send_again``).
_LATE_TURNS = 2

# The updates that show an agent at work on the turn it was sent. The others (its mode, how full its
# context is, its commands) are told of a session whether or not a turn of it began.
_AT_WORK = frozenset({"agent_message_chunk", "agent_thought_chunk", "plan", "plan_update"})


def _late_result(tool: str, result: str, origin: int) -> _Own:
    """Return what the agent is told of a call of the host's ``tool`` that it was told goes on, now that it is done."""
    from config.prompts.prompts_nekopower_acp import ACP_TOOL_LATE_RESULT

    # Half of a character (of a page that was cut off, say) can be neither sent nor noted.
    result = result.encode("utf-8", "replace").decode("utf-8")
    return _Own(ACP_TOOL_LATE_RESULT.replace("<<TOOL>>", tool).replace("<<RESULT>>", result), origin, what=tool, failed=0)


def _to_send_again(late: list["_Own"]) -> list["_Own"]:
    """Return what is owed of the late results a turn was sent that went wrong, or was stopped: whether the agent has them is not known.

    One that went wrong with ``_LATE_TURNS`` turns may be what they fail over:
    the agent is told only that there was one, and is not sent it again.
    """
    from config.prompts.prompts_nekopower_acp import ACP_TOOL_RESULT_KEPT_BACK

    again = []
    for text in late:
        if text.failed is None:
            # A word about a result, not one.
            again.append(text)
        elif text.failed + 1 >= _LATE_TURNS:
            logger.warning("the late result of %s was sent with %d turns that went wrong; it is not sent again", text.what, _LATE_TURNS)
            again.append(_Own(ACP_TOOL_RESULT_KEPT_BACK.replace("<<TOOL>>", text.what), text.origin, what=text.what))
        else:
            again.append(_Own(str(text), text.origin, what=text.what, failed=text.failed + 1))
    return again


class _HostUnsure(Exception):
    """The host could not say whether a commission may be worked on (``_standing``), or could not be told that it gets
    nowhere (``_may_go_on_without``): the run ends in an error saying so."""


class _Own(str):
    """A text the driver sends of itself, and the turn it goes on from (``AcpSession.turn``); not numbered.

    ``last``: it is the turn's last word, whatever was queued after it (the word to hand over).
    ``what``: the host's tool whose late result it carries, or says there is none of.
    ``failed``: how many turns it was sent with went wrong; of a result only, else None.
    """

    origin: int
    last: bool
    what: str
    failed: int | None

    def __new__(cls, text: str, origin: int, last: bool = False, what: str = "", failed: int | None = None) -> "_Own":
        made = super().__new__(cls, text)
        made.origin = origin
        made.last = last
        made.what = what
        made.failed = failed
        return made


def _in_order(texts: list[str]) -> list[str]:
    """Return what a turn is sent, in the order it was queued, but for what is to be its last word."""
    return [text for text in texts if not getattr(text, "last", False)] + [
        text for text in texts if getattr(text, "last", False)
    ]


def _numbers_of(texts: list[str]) -> list[int]:
    return [text.number for text in texts if isinstance(text, _Given)]


@dataclass(slots=True)
class AcpSession:
    spec: protocol.TaskAgentSpec
    # Done once the attempt to create the session is over.
    opening: asyncio.Future[None]
    # The task that creates it, while it does.
    opener: asyncio.Task[tuple[bool, list[str]]] | None = None
    process: AcpProcess | None = None
    # The id the agent knows the session by.
    agent_id: str = ""
    seq: int = 0
    # Texts waiting to be sent: a prompt, and what was added since. Each
    # is a ``_Given``: it knows its number.
    queue: list[str] = field(default_factory=list)
    # How many texts the session was given (those it queued); the last one's number.
    given: int = 0
    # The number of the last text the session has taken, for ``ended.inputs``:
    # how many it took, where none was dropped on the way.
    taken: int = 0
    # Counts the runs that are over.
    runs: int = 0
    # Counts the turns (``session/prompt`` requests) that are over.
    turns: int = 0
    # Whether a turn is with the agent right now.
    in_turn: bool = False
    human_in_turn: bool = False
    # False until the agent took the first message, which carries the host's instructions.
    briefed: bool = False
    # Sessions of the agent its directory had before, which it could not take up.
    previous: tuple[str, ...] = ()
    # Whether the agent took up the session it had of this one: what was said in it is there.
    resumed: bool = False
    run: asyncio.Task[None] | None = None
    aborting: bool = False
    closing: asyncio.Future[None] | None = None
    # Tool calls the agent announced: id -> (name it is shown under, arguments).
    tool_calls: dict[str, tuple[str, Any]] = field(default_factory=dict)
    # Those of the turn under way that a request to the host was found to be (``call_in_flight``).
    carried_out: set[str] = field(default_factory=set)
    # Calls announced in the turn under way.
    prompt_calls: set[str] = field(default_factory=set)
    # Permission requests being decided right now.
    asks: set[asyncio.Task[Any]] = field(default_factory=set)
    # Text of the last reply of the run, and whether the run has said anything.
    last_text: str = ""
    last_message_id: str = ""
    spoke: bool = False
    # -- what only the default steps use -----------------------------------
    # What is known of each call announced: its kind, where it reads or writes.
    calls: dict[str, CallFacts] = field(default_factory=dict)
    # The reply under way goes on with the next piece of text (no tool was called since).
    reply_open: bool = False
    # How much work the commission under way took, where that is limited (``limits.py``).
    meter: "WorkMeter | None" = None
    # Wakes when a turn's time is up.
    clock: asyncio.Task[None] | None = None
    # Done once the user answered whether the commission may go on; while it is not, nothing is decided.
    limit_asked: asyncio.Future[None] | None = None
    # That, where it was begun for a request that was turned away (``_may_ask``). It waits for the user, so nothing
    # may wait for it: it ends with the session (``_stop_asking``).
    asking: asyncio.Task[bool] | None = None
    # What its requests used is counted, and its end is told next: nothing is put down to it any more (``_all_counted``).
    counted_up: bool = False
    # The user allowed no more: the session has the turn it hands over in, and no other.
    winding_up: bool = False
    # The turn under way was stopped by the driver, to go on in the next (once the user answered, or to hand over in).
    cut: bool = False
    # A model request of the turn under way was not sent on (``_may_ask``): what its agent says of that is not the user's to read.
    turned_away: bool = False
    # The turn under way, or the last one: counted from 1 as each is sent.
    turn: int = 0
    # Up to which turn the session was stopped (``abort``): what the driver would send of itself
    # to go on from one of those (a result that came in late) is not sent.
    stopped_upto: int = 0
    # The calls whose end was told in the turn under way: what they say after that is not heard.
    ended_calls: set[str] = field(default_factory=set)
    # The calls told of in the turns before, or between two, and not begun anew since: one may go on
    # beside the turn under way, and is no sign of work on that, however often it is told of.
    past_calls: set[str] = field(default_factory=set)
    # Set while the session waits between turns for results it was told come later (``_await_late``):
    # stopping or closing it ends the wait.
    waking: asyncio.Future[None] | None = None
    # Its process went while a run of it was under way: nothing more is sent, and the end is told
    # once the run is over and what the commission took is kept (``_on_process_gone``).
    gone: bool = False
    # The note is being written at the end of a turn (``_note_turn``).
    noting: bool = False
    # The steps of each plan of the session, by its id.
    plans: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    # Calls the host refused.
    denied: set[str] = field(default_factory=set)
    # The turn it last refused one in.
    refused_in: int = 0
    # The turn the agent last said or did something in (``_heard``): it has what that one was sent.
    heard_in: int = 0
    # The turn it last called a tool in, or asked whether it may.
    acted_in: int = 0
    # The texts of the host's that went with the turn under way, or with one that got no answer (their numbers).
    unanswered: list[int] = field(default_factory=list)
    # How many turns in a row the agent ended because something was not allowed,
    # since the host last sent it anything (``_may_go_on_without``).
    refused_turns: int = 0
    # Results the agent was told come later, which it has not got: they go with the next text the
    # host sends, and set nothing going themselves. In the note as well from the next time it is written:
    # till then a host that ends abruptly loses them (``_owe``).
    owed: list["_Own"] = field(default_factory=list)
    # Its note is written once at a time, in order (``_note``).
    note_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Writing it is not through, or failed last: it says what was so before, and is written again as the session ends.
    note_behind: bool = False
    # Nothing more is written of it: writing it was given up on as the session ended (``_note_last``).
    note_over: bool = False
    # What each call showed last, whole.
    shown: dict[str, str] = field(default_factory=dict)
    # The mode it is in, as it last said or was set to.
    mode: str = ""
    # How full its context is, and how much there is of it: as it said last, and as was told last (``_tell_context``).
    context: tuple[int, int] | None = None
    context_told: tuple[int, int] | None = None
    # ``seq`` right after it was last told that the agent tries again by itself (``_tell_retrying``).
    retrying_told: int = -1
    # What it reported done of its commission while more was waiting for it: told with how that ends
    # (``_on_report``). In the note too: the session may be let go of before that, as it waits for the user, say.
    reported: dict[str, Any] | None = None
    # The turn that was reported in: what was said in that one is no reply to what came after.
    reported_in: int = 0

    @property
    def id(self) -> str:
        return self.spec.session_id

    @property
    def busy(self) -> bool:
        return self.run is not None or bool(self.asks) or not self.opening.done() or self.closing is not None


def _same_directory(left: str, right: str) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


# How long is waited, in seconds, before a note that could not be got at is tried again.
_NOTE_PAUSES = (0.2, 0.5)


def _tried_again(what: Callable[[], Any]) -> Any:
    """Blocking: do ``what`` with a note's file, again a moment later where something else holds it (a virus scanner, say)."""
    for pause in _NOTE_PAUSES:
        try:
            return what()
        except (FileNotFoundError, NotADirectoryError):
            raise
        except OSError:
            time.sleep(pause)
    return what()


def _listed(value: Any) -> list[Any]:
    """What a note lists; nothing where it says something else there."""
    return value if isinstance(value, list) else []


def _read_note(session_dir: str, name: str = NOTE_FILE) -> dict[str, Any] | None:
    """Blocking: return what a session directory's note says, or None where there is none.

    One that is there and cannot be read is no missing one, and raises: the
    session begun anew for it would write its own note over the only word of
    which session of the agent this was, and of the results that one is owed.
    """
    try:
        data = json.loads(_tried_again(lambda: Path(session_dir, name).read_text(encoding="utf-8")))
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return None
    except OSError as exc:
        raise AcpSessionUnread(f"the note of its session could not be read, try again: {exc}") from exc
    return data if isinstance(data, dict) else None


def _write_note(
    session_dir: str, note: Mapping[str, Any], wanted: Callable[[], bool] = lambda: True, name: str = NOTE_FILE,
) -> None:
    """Blocking: write a session directory's note, unless it is no longer ``wanted`` once it could take the place of the one there."""
    directory = Path(session_dir)
    # Its own: one that was given up on may still be at it (``AcpRuntime._note_last``).
    temporary = directory / f"{name}.{uuid.uuid4().hex}.tmp"
    text = json.dumps(dict(note), ensure_ascii=False)

    def write() -> None:
        directory.mkdir(parents=True, exist_ok=True)
        try:
            temporary.write_text(text, encoding="utf-8")
            if wanted():
                os.replace(temporary, directory / name)
        finally:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)

    _tried_again(write)


class AcpRuntime:
    """``AgentRuntime`` whose sessions live in the processes of an ACP agent."""

    # What is raised when the agent cannot be used; a subclass names its own kind of it.
    Unavailable: type[AcpUnavailable] = AcpUnavailable
    # What a session and a process are; a subclass keeps more of them.
    _session_type: type[AcpSession] = AcpSession
    _given_type: type[_Given] = _Given

    def __init__(
        self,
        on_event: EventSink,
        host: HostBridge | None = None,
        *,
        name: str,
        launch: LaunchProvider | None = None,
        kind: "Kind | None" = None,
        idle_exit_seconds: float | None = None,
        environment: Mapping[str, str] | None = None,
        accounts: "AccountBook | None" = None,
        superseded: Callable[[AcpLaunch], bool] | None = None,
    ) -> None:
        """``name`` is what the agent is called in what is told of it; ``kind`` its catalog record, if it has one.

        ``accounts`` are those registered for the kind; without them every
        session works with the user's own sign-in. ``superseded`` says whether
        a process was started with a program another took the place of since
        (blocking): it goes on with the sessions it has, and is given no other.
        """
        self._name = name
        self._kind = kind
        self._accounts = accounts if kind is not None else None
        self._on_event = on_event
        self._host: HostBridge = host if host is not None else NoHost()
        self._launch = launch
        self._superseded = superseded
        self._idle_exit_seconds = idle_exit_seconds
        self._environment = environment
        self._sessions: dict[str, AcpSession] = {}
        self._processes: dict[Hashable, AcpProcess] = {}
        self._process_lock = asyncio.Lock()
        # Calls of ``shutdown`` at work right now; see ``RuntimeCore``.
        self._shutdowns = 0
        # Sessions being started, also those dropped meanwhile; shutting down waits for them.
        self._starting: list[AcpSession] = []
        # Keeps the tasks alive that tell the agent to drop a session nobody got.
        self._closing_quietly: set[asyncio.Task[None]] = set()
        # By session: what is done once the end of one whose process went is told, till when its note is being written.
        self._ending: dict[str, asyncio.Future[None]] = {}
        # Keeps active session-close tasks alive until completion.
        self._closing_tasks: set[asyncio.Task[None]] = set()
        # Processes being ended for having been idle; shutting down waits for them.
        self._retiring: set[asyncio.Task[None]] = set()
        self._build_services()

    def _build_services(self) -> None:
        """Make the host's tools and the listener they are served by, with what sends on the requests for the host's model."""
        from nekopower.dsh.endpoint import LocalEndpoint
        from nekopower.dsh.forward import ModelForwarder
        from nekopower.dsh.host_tools import HostTools

        self._forwarder = ModelForwarder(self._on_forwarded, gate=self._may_ask) if self._accounts is not None else None
        self._tools = HostTools(
            self._host, offered=OFFERED_TOOLS, call_seconds=self._tool_call_seconds,
            stamp=self._called_in, on_late=self._on_late_result, in_flight=self.call_in_flight,
        )
        self._endpoint = LocalEndpoint(forwarder=self._forwarder, tools=self._tools)

    # -- the steps a subclass takes in its own way -------------------------

    def _timeouts(self) -> Timeouts:
        from config.nekopower_settings import (
            ACP_CLOSE_SECONDS,
            ACP_IDLE_EXIT_SECONDS,
            ACP_READY_SECONDS,
            ACP_REQUEST_SECONDS,
            ACP_STDERR_LINES_KEPT,
        )

        return Timeouts(
            ready=ACP_READY_SECONDS, request=ACP_REQUEST_SECONDS, close=ACP_CLOSE_SECONDS,
            idle_exit=ACP_IDLE_EXIT_SECONDS, stderr_lines_kept=ACP_STDERR_LINES_KEPT,
        )

    def _shutdown_opening_wait(self) -> float:
        return _SHUTDOWN_OPENING_WAIT_SECONDS

    def _tool_call_seconds(self) -> float:
        from config.nekopower_settings import ACP_TOOL_CALL_SECONDS

        seconds = self._kind.tool_call_seconds if self._kind is not None else None
        return float(seconds) if seconds else float(ACP_TOOL_CALL_SECONDS)

    def _process_key(self, spec: protocol.TaskAgentSpec) -> Hashable:
        """Which process a session goes to: one for every session, for a kind that holds one in a process."""
        account = spec.account if self._accounts is not None and spec.account != _OWN_ACCOUNT else ""
        if spec.resume_only or (self._kind is not None and self._kind.sessions_per_process == 1):
            # One the user goes on with in its own program as well has a process to itself, which ends
            # with it: another would go on from what it read then, and write over what was said there since.
            return OwnProcess(spec.session_id, spec.workdir, account)
        if account == _HOST_ACCOUNT:
            # So does one that uses the host's model: by its process it is told whose request one is.
            return OwnProcess(spec.session_id, spec.workdir, account)
        return AccountProcess(account) if account else SHARED

    @staticmethod
    def _account_in(key: Hashable) -> str:
        """Return the account a process works with."""
        return (key.account if isinstance(key, (OwnProcess, AccountProcess)) else "") or _OWN_ACCOUNT

    async def _stale(self, process: AcpProcess) -> bool:
        """Whether a process nobody is in should be replaced by a new one for the next session."""
        return process.signed_out

    async def _of_another_program(self, process: AcpProcess) -> bool:
        """Whether a process is given no new session, though some are in it: its program was replaced since."""
        if self._superseded is None or process.launch is None:
            return False
        return await asyncio.to_thread(self._superseded, process.launch)

    async def _plan_launch(self, key: Hashable) -> LaunchPlan:
        """Work out what a process is started with; raises ``Unavailable`` when it cannot be."""
        if self._launch is None:
            raise self.Unavailable(f"{self._name} has nothing to be started with")
        from nekopower.runtime.tools.procs import env_for_task_agent_subprocess

        launch = await asyncio.to_thread(self._launch)
        # As the commands of a task agent get it: without the host's internal secrets.
        base = env_for_task_agent_subprocess(self._environment if self._environment is not None else os.environ)
        account = self._account_in(key)
        if account != _OWN_ACCOUNT:
            base = await self._environment_as(account)
        for name in launch.unset:
            base.pop(name, None)
        base.update(launch.env)
        await self._endpoint.start()
        settings, forwards = launch.settings, ""
        if account == _HOST_ACCOUNT:
            forwards, variables, more = self._pointed_at_host(key)
            base.update(variables)
            settings = {**settings, **more}
        if self._kind is not None:
            base.update(self._kind.cautious.settings_in(
                base, key.workdir if isinstance(key, OwnProcess) else "", settings,
            ))
        # A process of one session is started where that session works (some
        # agents work nowhere else); a shared one where no session does, as each says its own.
        cwd = key.workdir if isinstance(key, OwnProcess) else os.path.expanduser("~")
        return LaunchPlan(argv=list(launch.argv), cwd=cwd, env=base, extra={"launch": launch, "forwards": forwards})

    # -- the model the user set up with the host ---------------------------

    def _pointed_at_host(self, key: Hashable) -> tuple[str, Mapping[str, str], Mapping[str, Any]]:
        """Have the forwarder take what the process of a session is about to ask; returns its token, and what points the kind there."""
        from nekopower.acp.accounts import Forwarded, interface_of
        from nekopower.dsh.forward import ANY_MODEL, is_makers_own

        assert isinstance(key, OwnProcess) and self._kind is not None
        assert self._accounts is not None and self._forwarder is not None
        way, session = self._accounts.host_way(self._kind.id), self._sessions.get(key.session_id)
        if way is None or session is None:
            raise self.Unavailable(f"{self._name} cannot use the model set up with the host", code="host_model_unsupported")
        model = session.spec.model
        token = self._endpoint.issue_process_token()
        # (Told by the session itself, and not by its id: it may be over by then, and still be the one that used it.)
        own = is_makers_own(model)
        self._forwarder.bind(
            token, ANY_MODEL, session.id, model, lambda _id, used, took: self._on_forwarded(session, used, took),
            held=not (own and way.knows_anthropic),
        )
        variables, settings = way.points(Forwarded(
            url=self._endpoint.model_url, token=token, model=model.model,
            interface=interface_of(model.provider_type, model.api_protocol, model.base_url) or "chat", window=model.context_window,
            output=model.max_output_tokens, anthropic=own,
        ))
        return token, variables, settings

    async def _may_ask(self, session_id: str) -> Any:
        """Say whether a model request of a session's process is sent on (``ModelForwarder``); returns why not, or None.

        Only while a turn of the session is under way: what it left running
        finds the token still, and asks for nobody then. And only where the
        host lets the commission use more, which the built-in runtime asks
        before each request as well. That answer never waits for the user:
        the program would give the request up. Where they are to be asked, the
        turn is stopped first (``_limit_reached``).
        """
        from nekopower.dsh.forward import Refused

        session = self._sessions.get(session_id)
        if session is None or not session.in_turn or self._stopping(session):
            return Refused("no turn of this session is under way", "no_turn")
        if "budget" not in self._host.capabilities:
            return None
        turn = session.turn
        try:
            reply = await self._host.call(session.id, "budget", {"forwarded": True, "told": session.winding_up})
        except Exception:  # noqa: BLE001 - more is allowed by an answer only; the program tries again
            logger.warning("asking whether a %s session may use more failed", self._name, exc_info=True)
            return Refused("the host could not say whether more may be used", "host_unsure", status=503)
        if self._past(session) or not session.in_turn or session.turn != turn or self._stopping(session):
            return Refused("the turn is over", "no_turn")
        reply = reply if isinstance(reply, Mapping) else {}
        notice = reply.get("notice")
        if reply.get("stop") is True:
            stopping = asyncio.ensure_future(self.abort(session.id))
            self._closing_quietly.add(stopping)
            stopping.add_done_callback(self._closing_quietly.discard)
        elif reply.get("ask") is True:
            # Once, however many requests come to the limit at the same moment.
            if session.asking is None or session.asking.done():
                session.asking = asyncio.ensure_future(self._limit_reached(session, "tokens"))
        elif isinstance(notice, str) and notice and not session.winding_up:
            # Begun in a turn before, or in a process that is gone: it is told so in a turn of its own.
            self._wind_up(session, notice)
        else:
            return None
        session.turned_away = True
        # What was begun is, before the program has its answer: the turn that ends with it is one that was stopped.
        await asyncio.sleep(0)
        return Refused("this work has used as much as it may; the user is being asked", "usage_limit")

    @staticmethod
    def _stop_asking(session: AcpSession) -> None:
        """A session is over: the user is asked no more whether it may use more."""
        if session.asking is not None and session.asking is not asyncio.current_task():
            session.asking.cancel()

    def _on_forwarded(self, session: AcpSession, metadata: dict[str, Any], took: Any) -> None:
        """Tell what one model request of a session used, as its endpoint said. How full its context is, the program says itself."""
        from nekopower.runtime.model import usage_from_metadata

        usage = usage_from_metadata(metadata)
        if not (usage.input or usage.cache_read or usage.cache_write or usage.output):
            return
        if session.counted_up:
            # By its id it would be put down to whatever commission has the session by now.
            logger.warning("what a request of a %s session used was known only after its end, and is not counted", self._name)
            return
        self._emit(session, protocol.UsageEvent(
            session_id=session.id, input=usage.input, output=usage.output, cache_read=usage.cache_read,
            cache_write=usage.cache_write, reasoning=usage.reasoning, total_tokens=usage.total_tokens,
            duration_ms=took.duration_ms, first_output_ms=took.first_output_ms, model=session.spec.model.model,
            # Not known to go on from the request before: its helpers ask as well, each with a conversation of its own.
            # So nothing is learned from it of how long the model's cache lasts.
            prefix_changed=True, forwarded=True,
        ))

    async def _all_counted(self, session: AcpSession) -> None:
        """Have what a session that is over still has under way given up, and told, before its end is.

        For as long as a close may take at most. What is known only later is
        not told: the host would take it for the next commission's. And its
        process asks for nothing more, though it may take a while to end:
        what it asked then would be let by as the next session's of that id.
        """
        process = session.process
        try:
            if process is not None and process.forwards and self._forwarder is not None:
                self._release_process(process)
                # (Nothing of the waiting is left after that, for a shutdown to wait for once more.)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self._timeouts().close):
                        await self._forwarder.end(process.forwards)
        finally:
            session.counted_up = True

    # -- the accounts registered for the kind ------------------------------

    async def _environment_as(self, account: str) -> dict[str, str]:
        """Return what a process is started with to work with a registered account; raises ``Unavailable`` when it cannot."""
        assert self._accounts is not None and self._kind is not None
        try:
            return await self._accounts.environment(self._kind.id, account)
        except AccountRefused as exc:
            why = _ACCOUNT_REFUSED.get(exc.code, "it cannot be used just now")
            raise self.Unavailable(
                f"{self._name} cannot work with the account chosen: {why}", code=exc.code, account=account,
            ) from exc

    async def _tell_accounts(self, telling: Awaitable[None]) -> None:
        """Have something of an account written down; nothing waits on whether it could be."""
        try:
            await telling
        except (AccountRefused, OSError) as exc:
            logger.warning("what became of an account of %s could not be written down (%s)", self._name, type(exc).__name__)

    async def _over_account(self, session: AcpSession, error: AcpError) -> tuple[str | None, dict[str, Any]]:
        """Return the code of an error that is about the account a session works with, and what goes with it; None for any other."""
        if self._accounts is None or self._kind is None:
            return None, {}
        account = session.spec.account or _OWN_ACCOUNT
        if account == _HOST_ACCOUNT:
            # No account of the kind's: what went wrong is the model's the user set up, and is told as that.
            return None, {}
        gone = quota_gone(error)
        if gone is not None:
            if gone["resets_at"] is None:
                gone["resets_at"] = await self._quota_back_at(session, account)
            return "account_quota", {"account": account, **gone}
        if error.code != _AUTH_REQUIRED:
            return None, {}
        if self._kind.asks_sign_in_offline:
            # Nothing is said of the account then. It found out as its process came up: the
            # next session has one of its own.
            if session.process is not None:
                session.process.signed_out = True
            return "account_or_network", {"account": account}
        await self._not_signed_in(session)
        return "account_needs_login", {"account": account}

    def _why(self, session: AcpSession, error: AcpError) -> str:
        """What a turn that went wrong is reported with.

        Codex answers a turn that failed with nothing but "Internal error",
        and says what went wrong just before, as the last paragraph of a
        message without a number. That goes with it then.
        """
        account = session.spec.account
        if error.code == _AUTH_REQUIRED and self._kind is not None and (
            self._kind.asks_sign_in_offline or account == _HOST_ACCOUNT
        ):
            return self._refusal(error, account)
        said = ""
        if (
            error.code == _INTERNAL_ERROR and error.detail.strip(" .").casefold() == "internal error"
            and session.reply_open and not session.last_message_id
        ):
            said = " ".join(session.last_text.strip().rsplit("\n\n", 1)[-1].split())
        if not said:
            return error.detail
        from config.nekopower_settings import ACP_SAID_BEFORE_ERROR_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        return f"{error.detail}: {truncate_to_tokens(said, ACP_SAID_BEFORE_ERROR_MAX_TOKENS)}"

    async def _quota_back_at(self, session: AcpSession, account: str) -> float | None:
        """Ask an agent that refused a turn for want of quota, and did not say until when, what is left; no model is asked."""
        assert self._accounts is not None and self._kind is not None
        if session.process is None:
            return None
        try:
            answer = await session.process.connection.request(QUOTA_STATUS, {}, timeout=_BACK_AT_SECONDS)
        except (AcpClosed, AcpError, asyncio.TimeoutError):
            return None
        await self._tell_accounts(self._accounts.note_quota(self._kind.id, account, answer))
        return back_at(read_quota(answer))

    async def _not_signed_in(self, session: AcpSession) -> None:
        if session.process is not None:
            session.process.signed_out = True
        if self._accounts is not None and self._kind is not None:
            account = session.spec.account or _OWN_ACCOUNT
            await self._tell_accounts(self._accounts.note_not_signed_in(self._kind.id, account))

    async def _must_be_signed_in(self, session: AcpSession) -> None:
        """Ask an agent that opens a session without it whether somebody is signed in; raises ``Unavailable`` if nobody is.

        Otherwise its commission would be taken, and fail at its first turn.
        """
        process = session.process
        assert process is not None
        try:
            state, _who = read_auth(await process.connection.request(AUTH_STATUS, {}, timeout=_SIGNED_IN_SECONDS))
        except AcpClosed:
            raise
        except (AcpError, asyncio.TimeoutError):
            # It does not say: its first turn will.
            return
        if state != STATE_NEEDS_LOGIN:
            return
        await self._not_signed_in(session)
        raise self.Unavailable(
            f"{self._name} is not signed in: sign in with its own program, then try again",
            code="account_needs_login", account=session.spec.account or _OWN_ACCOUNT,
        )

    async def let_go_of(self, account: str) -> bool:
        """End the processes that are up for an account, and the idle sessions in them; return once they are gone.

        Returns False, and ends nothing, where a session in one of them is at
        work, or one is on its way in: its process, which is not among those
        yet, was given the account as it was. (It is not waited for: it may
        itself wait for the account, which whoever asks here has in hand.)
        """
        if any((session.spec.account or _OWN_ACCOUNT) == account for session in self._starting):
            return False
        # Also one that another took the place of, for as long as sessions are in it (``_ensure_process``).
        up = (*self._processes.values(), *(session.process for session in self._sessions.values() if session.process is not None))
        there = list({
            id(process): process for process in up if self._account_in(process.key) == account and not process.retiring
        }.values())
        if any(session.busy for process in there for session in process.sessions.values()):
            return False
        # With nothing awaited since the look: what comes for the account from here on gets a process of its own.
        for process in there:
            self._retire_apart(process)
        if self._retiring:
            # (Some may have been on their way out already.) They go on ending where whoever waits here goes away.
            await asyncio.wait(set(self._retiring))
        return True

    def _make_process(self, key: Hashable, connection: AcpConnection, plan: LaunchPlan) -> AcpProcess:
        return AcpProcess(
            key=key, connection=connection, launch=plan.extra.get("launch"), forwards=plan.extra.get("forwards") or "",
        )

    def _release_process(self, process: AcpProcess) -> None:
        """Give back what a process held that is not its sessions' (it did not start, or is gone)."""
        if process.forwards and self._forwarder is not None:
            from nekopower.dsh.forward import ANY_MODEL

            self._endpoint.revoke_process_token(process.forwards)
            self._forwarder.release(process.forwards, ANY_MODEL)

    async def _accept_agent(self, process: AcpProcess, answer: Any, plan: LaunchPlan) -> None:
        """Read what the agent said it can do; raises ``Unavailable`` when it cannot be used."""
        del plan
        from nekopower.acp.handshake import HandshakeRefused, negotiate

        try:
            process.agent = negotiate(answer, self._kind.withheld if self._kind is not None else ())
        except HandshakeRefused as exc:
            raise self.Unavailable(f"{self._name} cannot be used: {exc}") from exc

    def _unsupported(self, spec: protocol.TaskAgentSpec) -> str | None:
        """Why a session cannot be had at all, before anything is started; None where it can."""
        del spec
        return None

    def _read_session_note(self, session_dir: str) -> dict[str, Any] | None:
        return _read_note(session_dir)

    def _seat(self, session: AcpSession, process: AcpProcess, known: dict[str, Any] | None) -> None:
        """Make room for a session in a process, before it is put there; raises ``Unavailable`` for none."""
        del session, process, known

    def _open_tools(self, session: AcpSession) -> list[str]:
        """Make a session's tools; returns their names as the built-in runtime names them."""
        spec = session.spec
        return self._tools.open(
            session.id,
            workdir=spec.workdir,
            session_dir=spec.session_dir,
            top_level=spec.top_level,
            disabled=tuple(spec.disabled_tools),
            emit_report=lambda payload: self._on_report(session, payload),
            knows=lambda: self._knows(session),
            partners=bool(spec.partners),
        )

    def _mcp_servers(self, session: AcpSession, tools: list[str]) -> list[dict[str, Any]]:
        """Return the MCP servers a session is handed: the host's tools, over HTTP or through the bridge."""
        from config.prompts.prompts_nekopower_dsh import HOST_SERVICE

        if not tools:
            return []
        process = session.process
        token = self._endpoint.issue(session.id)
        if process is not None and process.agent is not None and process.agent.http:
            return [{
                "type": "http",
                "name": HOST_SERVICE,
                "url": self._endpoint.tools_url,
                "headers": [{"name": "Authorization", "value": f"Bearer {token}"}],
            }]
        from nekopower.acp.bridge import bridge_command

        command = bridge_command()
        if command is None:
            logger.warning("%s takes no tools over HTTP and the bridge cannot be started here: no host tools", self._name)
            return []
        return [{
            "name": HOST_SERVICE,
            "command": command[0],
            "args": list(command[1:]),
            "env": [
                {"name": "NEKO_ACP_BRIDGE_URL", "value": self._endpoint.tools_url},
                {"name": "NEKO_ACP_BRIDGE_TOKEN", "value": token},
            ],
        }]

    def _session_meta(self) -> dict[str, Any]:
        """Return what goes with a request that begins a session or takes one up: what its kind is to be told, if anything."""
        meta = self._kind.cautious.session_meta if self._kind is not None else None
        return {"_meta": dict(meta)} if meta else {}

    def _can_take_up(self, process: AcpProcess) -> bool:
        return process.agent is not None and process.agent.takes_up

    async def _take_up(
        self, process: AcpProcess, session: AcpSession, agent_id: str, servers: list[dict[str, Any]]
    ) -> Any:
        """Take an agent's session up again; returns its answer. What a load replays is not told (see ``_open``)."""
        method = "session/resume" if process.agent is not None and process.agent.resume else "session/load"
        return await process.connection.request(
            method,
            {"sessionId": agent_id, "cwd": session.spec.workdir, "mcpServers": servers, **self._session_meta()},
            timeout=self._timeouts().request,
        )

    def _gone(self, error: AcpError) -> bool:
        """Whether an agent's refusal to take a session up says that it has no such session.

        That is a refusal of the parameters or of an unknown resource. Anything
        else (an error inside it, a service it cannot reach) says nothing of
        the session, which may well be there: starting another would leave
        that one behind for good, with what was said in it.
        """
        return error.code in (_INVALID_PARAMS, _RESOURCE_NOT_FOUND)

    async def _session_opened(self, session: AcpSession, answer: Any) -> None:
        """Set a session up once the agent has it: here, the kind's most careful mode."""
        cautious = self._kind.cautious if self._kind is not None else None
        if cautious is None or not cautious.modes:
            return
        process = session.process
        assert process is not None
        modes = answer.get("modes") if isinstance(answer, Mapping) else None
        # One that says nothing of its modes (on taking a session up, say) is set to the first
        # all the same.
        available = {
            str(mode.get("id")) for mode in modes.get("availableModes") or [] if isinstance(mode, Mapping)
        } if isinstance(modes, Mapping) else None
        wanted = next((mode for mode in cautious.modes if available is None or mode in available), None)
        if wanted is None:
            raise self.Unavailable(
                f"{self._name} offers none of the modes it is to be started in ({', '.join(cautious.modes)})"
            )
        session.mode = wanted
        # Set also where the agent says it is in that mode already. What it says is the name of
        # the mode, and not that the mode's rules hold: Codex begins a session it calls read-only
        # with what it asks about answered by a reviewer of its own, until it is set to that mode.
        try:
            await process.connection.request(
                "session/set_mode", {"sessionId": session.agent_id, "modeId": wanted}, timeout=self._timeouts().request
            )
        except AcpClosed:
            raise
        except AcpError as exc:
            raise self.Unavailable(
                f"{self._name} could not be put in the mode it is to be started in ({wanted}): {exc.detail}"
            ) from exc

    def _can_close(self, process: AcpProcess) -> bool:
        return process.agent is not None and process.agent.close

    def _hold_back(self, session: AcpSession) -> Any:
        """Return what of a session is to be given back only once the agent let it go (see ``_close_quietly``)."""
        del session
        return None

    def _give_back(self, process: AcpProcess, held: Any) -> None:
        del process, held

    def _mark_given(self, session: AcpSession, given: _Given, *, human: bool, opening: bool) -> None:
        """Note what a text is to a session as it is queued. A new commission begins with an opening.

        Its count begins once the host said it may be worked on (``_standing``), not here.
        """
        del session, given, human, opening

    def _count_from(self, session: AcpSession, standing: Mapping[str, Any]) -> None:
        """Count what a commission takes from where it stands, as the host says it: what it took, and what the user set (``limits.py``)."""
        from nekopower.acp.limits import WorkMeter

        if session.clock is not None:
            session.clock.cancel()
            session.clock = None
        session.meter = WorkMeter.from_settings(standing.get("limits"), standing.get("took"))
        session.winding_up = False

    def _run_starting(self, session: AcpSession) -> None:
        del session

    def _before_turn(self, session: AcpSession, texts: list[str]) -> None:
        del session, texts

    def _prompt_blocks(self, session: AcpSession, work: str, texts: list[str]) -> list[dict[str, Any]]:
        """Return what a turn is sent: the text, and the pictures that came with it where the agent takes them."""
        blocks: list[dict[str, Any]] = [{"type": "text", "text": work}]
        process = session.process
        if process is not None and process.agent is not None and process.agent.images:
            for text in texts:
                for image in getattr(text, "images", ()):
                    blocks.append({"type": "image", "data": image.data, "mimeType": image.mime_type})
        return blocks

    def _turn_settled(self, session: AcpSession) -> None:
        """A turn's request is over: what was announced in it and is not over is let go of."""
        session.past_calls |= session.prompt_calls | session.ended_calls
        for call_id in session.prompt_calls:
            session.tool_calls.pop(call_id, None)
            session.calls.pop(call_id, None)
            session.shown.pop(call_id, None)
            session.denied.discard(call_id)
        session.carried_out.clear()

    def _turn_answered(self, session: AcpSession, answer: Any, sent: list[int]) -> None:
        del session, answer, sent

    async def _run_finishing(self, session: AcpSession) -> None:
        del session

    async def _shutdown_done(self) -> None:
        """What is ended once every process is."""
        if self._forwarder is not None:
            await self._forwarder.aclose()

    # -- state ------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._name

    @property
    def session_ids(self) -> list[str]:
        return list(self._sessions)

    def resumed(self, session_id: str) -> bool:
        """Whether an open session goes on in the agent's session it had: what was said in it is there.

        False for one that the agent began anew, having nothing to take up or
        no longer being able to (its record is gone, the working directory is
        another): whatever the session was told before is not in it.
        """
        session = self._sessions.get(session_id)
        return session is not None and session.resumed

    @property
    def process_ids(self) -> list[int]:
        """Process ids of the agent processes running right now."""
        return [pid for pid in (process.connection.pid for process in self._processes.values()) if pid is not None]

    @property
    def endpoint(self) -> Any:
        return self._endpoint

    def agent_of(self) -> dict[str, Any] | None:
        """What is used of the agent, as its running process said; None while none runs."""
        for process in self._processes.values():
            if process.agent is not None and not process.retiring:
                return process.agent.to_json()
        return None

    # -- events -----------------------------------------------------------

    def _deliver(self, message: dict[str, Any]) -> None:
        try:
            self._on_event(message)
        except Exception:  # noqa: BLE001 - a broken sink must not stop the driver
            logger.exception("the event sink failed")

    def _emit(self, session: AcpSession, event: Any) -> None:
        event.seq = session.seq
        session.seq += 1
        self._deliver(protocol.dump(event))

    def _reject(
        self, session_id: str, command: str, message: str, serial: int | None = None, *, ask_id: str | None = None,
        code: str | None = None, params: Mapping[str, Any] | None = None,
    ) -> None:
        self._deliver(
            protocol.dump(
                protocol.ErrorEvent(
                    session_id=session_id, command=command, message=message, serial=serial, ask_id=ask_id,
                    code=code, params=dict(params or {}),
                )
            )
        )

    def _on_report(self, session: AcpSession, payload: dict[str, Any]) -> None:
        if self._sessions.get(session.id) is not session:
            # From a call of a session that is gone: under its id there may be
            # another session by now, whose report this is not.
            return
        status, given = payload["status"], payload.get("given")
        if status == "ready" and self._goes_on_with_more(session):
            # It has not seen yet what was said since. Told as done, its commission would be
            # over, and what it reports of the rest heard by nobody.
            self._keep_reported(session, together(session.reported, payload))
            payload = {
                "status": "progress", "summary": payload.get("summary"), "details": payload.get("details"), "done_so_far": True,
            }
        elif status not in ("progress", "waiting"):
            payload = together(session.reported, payload)
            # All of it is in this one, and the host's from here on, which keeps it where it does not
            # take it for over yet (``nekopower.runtime.reported``).
            self._keep_reported(session, None)
        self._emit(
            session,
            protocol.ReportEvent(
                session_id=session.id,
                status=payload["status"],
                summary=str(payload.get("summary") or ""),
                details=payload.get("details"),
                delivery=payload.get("delivery"),
                artifacts=payload.get("artifacts"),
                create_pr=payload.get("create_pr") is True,
                done_so_far=payload.get("done_so_far") is True,
                given=given,
            ),
        )

    @staticmethod
    def _knows(session: AcpSession) -> int:
        """Return up to which of the texts it was given a session was handed: not of what waits for its turn yet."""
        return min((text.number for text in session.queue if isinstance(text, _Given)), default=session.given + 1) - 1

    @staticmethod
    def _goes_on_with_more(session: AcpSession) -> bool:
        """Whether something the host sent waits for the turn under way to be over, and gets a turn then."""
        return (
            any(isinstance(text, _Given) for text in session.queue)
            and not session.aborting and not session.winding_up and not session.gone and session.closing is None
        )

    @staticmethod
    def _keep_reported(session: AcpSession, report: dict[str, Any] | None) -> None:
        """Keep what was reported and is not told as a report yet, or that all of it is; the note says so by the time the session is let go of."""
        if report is None and session.reported is None:
            return
        session.reported, session.reported_in = _untold(report), session.turn
        session.note_behind = True

    @staticmethod
    def _reported_note(session: AcpSession) -> dict[str, Any] | None:
        """What the note says of what is kept so, and of which commission it is; None where nothing is."""
        if session.reported is None:
            return None
        of = session.spec.commission_id
        return {**session.reported, **({"commission": of} if of else {})}

    @staticmethod
    def _last_words(session: AcpSession) -> dict[str, Any]:
        """Return what its end says of a run that is over (``EndedEvent``): its last reply, after what it reported done before that was not told since.

        Whether its commission is over with it is the host's to say, as of any
        run that ends without a report: task agents it started may be at work,
        the user may be asked something, or have allowed it no more.
        """
        if session.reported is None:
            return {"text": session.last_text}
        return after(session.reported, session.last_text)

    def _own_tools(self, session: AcpSession) -> dict[str, frozenset[str]]:
        """The host's own tools a session is offered: each name an agent may give a call of one, and what it may be given.

        Each kind spells an MCP tool its way. What it is given is what the
        tool takes, by its parameters (``permissions.requests_of``).
        """
        from config.prompts.prompts_nekopower_dsh import HOST_SERVICE

        return {
            name: keys
            for tool, keys in self._tools.parameters(session.id).items()
            if tool in OWN_TOOLS
            for name in (f"mcp__{HOST_SERVICE}__{tool}", f"{HOST_SERVICE}.{tool}", f"{HOST_SERVICE}_{tool}",
                         f"{HOST_SERVICE}/{tool}", f"{HOST_SERVICE}__{tool}")
        }

    @staticmethod
    def _heard(session: AcpSession, *, acts: bool = False) -> None:
        """The agent said something, or acts (called a tool, asked whether it may): it is at work on the turn under way, if any."""
        if session.in_turn:
            session.heard_in = session.turn
            if acts:
                session.acted_in = session.turn

    @staticmethod
    def _of_an_earlier_turn(session: AcpSession, call_id: str) -> bool:
        """Whether a call was begun in a turn that is over, and not in the one under way."""
        return call_id in session.past_calls

    @staticmethod
    def _worked_on(session: AcpSession) -> list[int]:
        """Return the texts of the host's the agent had begun to act on in a turn it did not end (``EndedEvent.worked_on``).

        Not where it only said something: Codex and Claude Code say what
        went wrong with their service as a reply, and fail the turn then.
        """
        return list(session.unanswered) if session.acted_in == session.turn else []

    def _called_in(self, session_id: str) -> int:
        """Return the turn a call of one of the host's tools is made in, as it is made."""
        session = self._sessions.get(session_id)
        if session is None:
            return 0
        self._heard(session, acts=True)
        return session.turn

    def _call_told(self, session: AcpSession, call_id: str) -> tuple[str, Any]:
        """Return the tool a call in flight is of, by the name the host knows it by, and what it is given."""
        from config.prompts.prompts_nekopower_dsh import HOST_SERVICE

        facts = session.calls.get(call_id)
        return (host_name_of(facts, HOST_SERVICE, OWN_TOOLS), given_to(facts)) if facts is not None else ("", None)

    def call_in_flight(self, session_id: str, tool: str, arguments: Mapping[str, Any]) -> str | None:
        """Return the id the agent told a call under that is carried out now, by the tool and what it is given; None where it told of none.

        Each is returned once: of several that are alike, the next is the next one's.
        Where it is called from a piece of code the agent told of, that is the
        call: only one that is the only such in flight, which any number may come from.
        """
        from config.prompts.prompts_nekopower_dsh import HOST_SERVICE

        session = self._sessions.get(session_id)
        if session is None:
            return None
        for call_id in session.tool_calls:
            if call_id not in session.carried_out and self._call_told(session, call_id) == (tool, arguments):
                session.carried_out.add(call_id)
                return call_id
        in_code = [call_id for call_id, facts in session.calls.items() if calls_in_code(facts, HOST_SERVICE, tool)]
        return in_code[0] if len(in_code) == 1 else None

    def _on_late_result(self, session_id: str, tool: str, text: str, origin: int | None) -> None:
        """A call of one of the host's tools ended after its caller was told it goes on: its result is sent.

        ``origin`` is the turn the call was made in. Where the session was
        stopped since, it waits for what the host sends next
        (``_queue_own``): the agent is not set going again by it.
        """
        session = self._sessions.get(session_id)
        if session is None:
            logger.info("%s session %s is over: what came of %s late is not sent", self._name, session_id, tool)
            return
        late = _late_result(tool, text, origin if origin is not None else session.turn)
        if session.closing is not None or self._shutdowns:
            self._owe(session, late, told=False)
            return
        self._queue_own(session, late, origin=late.origin)

    # -- processes --------------------------------------------------------

    async def prepare(self, model: protocol.ModelConfig) -> None:
        """Make the agent ready to take a session; raises ``Unavailable`` when it cannot be.

        Brings the shared process up, where the kind has one, which tells
        whether the agent starts and speaks the protocol. A kind with a
        process for each session is not started before a session is.
        """
        del model
        if self._shutdowns:
            raise self.Unavailable("the runtime is shutting down")
        if self._kind is not None and self._kind.sessions_per_process == 1:
            return
        if self._accounts is not None:
            # There is a process for each account, and which one a session works with is not known here.
            return
        await self._ensure_process(SHARED)

    async def _ensure_process(self, key: Hashable) -> AcpProcess:
        async with self._process_lock:
            process = self._processes.get(key)
            if process is not None and process.connection.alive and not process.retiring and not process.unreleased:
                replaced_program = await self._of_another_program(process)
                changed = not process.sessions and await self._stale(process)
                # Looked at again: meanwhile it may have been ended for being idle.
                if process.connection.alive and not process.retiring:
                    if not replaced_program and (process.sessions or not changed):
                        return process
                    if not process.sessions:
                        # Nobody is in it and it was started otherwise than one
                        # would be now: the next session gets one as it is now.
                        await self._retire(process)
            replaced = self._processes.get(key)
            process = await self._start_process(key)
            self._processes[key] = process
            if replaced is not None and replaced is not process:
                # One given no new session (``unreleased``, or of another program): it ends once it has none.
                self._end_if_done(replaced)
            return process

    async def _start_process(self, key: Hashable) -> AcpProcess:
        from nekopower.acp.handshake import initialize_params

        timeouts = self._timeouts()
        plan = await self._plan_launch(key)
        holder: list[AcpProcess] = []
        connection = AcpConnection(
            on_notification=lambda method, params: self._on_notification(holder[0], method, params),
            on_request=lambda method, params: self._on_request(holder[0], method, params),
            on_stderr=lambda line: self._on_stderr(holder[0], line),
            on_closed=lambda: self._on_process_gone(holder[0]),
            stderr_lines_kept=timeouts.stderr_lines_kept,
        )
        process = self._make_process(key, connection, plan)
        holder.append(process)
        try:
            await connection.open(
                plan.argv, cwd=plan.cwd, env=plan.env, through=getattr(plan.extra.get("launch"), "through", None),
            )
        except BaseException as exc:
            self._release_process(process)
            if isinstance(exc, OSError):
                raise self.Unavailable(f"{self._name} could not be started: {exc}") from exc
            raise
        try:
            answer = await connection.request("initialize", initialize_params(), timeout=timeouts.ready)
            await self._accept_agent(process, answer, plan)
        except BaseException as exc:
            process.retiring = True
            await asyncio.shield(connection.close(timeouts.close))
            if isinstance(exc, AcpUnavailable):
                raise
            if isinstance(exc, asyncio.TimeoutError):
                raise self.Unavailable(f"{self._name} did not answer in time{self._stderr_note(connection)}") from exc
            if isinstance(exc, AcpError):
                raise self.Unavailable(
                    f"{self._name} could not be started: {exc.detail}{self._stderr_note(connection)}"
                ) from exc
            raise
        process.watcher = asyncio.ensure_future(self._watch_idle(process))
        return process

    @staticmethod
    def _stderr_note(connection: AcpConnection) -> str:
        tail = " | ".join(list(connection.stderr_tail)[-3:])
        return f" ({tail[:400]})" if tail else ""

    def _on_stderr(self, process: AcpProcess, line: str) -> None:
        del process
        logger.debug("%s: %s", self._name, line[:500])

    def _on_process_gone(self, process: AcpProcess) -> None:
        """The agent's process ended: its sessions end with it."""
        process.retiring = True
        self._release_process(process)
        if self._processes.get(process.key) is process:
            del self._processes[process.key]
        if process.watcher is not None:
            process.watcher.cancel()
        orphans, process.sessions = list(process.sessions.values()), {}
        process.by_agent_id.clear()
        for session in orphans:
            self._stop_late(session)
            self._forget(session)
            if not session.opening.done():
                # Its start is waiting for the agent's answer and reports the failure itself.
                continue
            if session.closing is not None and not session.closing.done():
                # Its close is waiting for the agent's answer and announces the end itself.
                self._ending[session.id] = session.closing
                continue
            if (
                self._kind is not None and (session.in_turn or session.noting)
                and session.run is not None and not session.run.done()
            ):
                # Its run is at a turn it is told now went nowhere (or writing what the one before
                # took): over first, and what the commission took kept, before the end is told. A session taken up as soon as it is told finds
                # the count as it is, and nothing of the old one is written over it. (Between
                # turns, waiting for the user say, nothing of it is unkept: told at once.)
                session.gone = True
                over = session.run
            elif session.owed or session.note_behind or process.forwards:
                # Noted first, and counted, for the same reason.
                over = None
            else:
                self._tell_gone(session)
                continue
            task = self._ending[session.id] = asyncio.ensure_future(self._note_and_tell_gone(session, over))
            self._closing_quietly.add(task)
            task.add_done_callback(self._closing_quietly.discard)

    async def _note_and_tell_gone(self, session: AcpSession, run: asyncio.Task[None] | None) -> None:
        try:
            await self._all_counted(session)
            await self._note_last(session, run)
        finally:
            del self._ending[session.id]
            self._tell_gone(session)

    def _tell_gone(self, session: AcpSession) -> None:
        self._emit(
            session,
            protocol.EndedEvent(
                session_id=session.id, reason="error", error=protocol.PROCESS_EXITED_ERROR, given=session.given,
                open_inputs=list(session.unanswered), worked_on=self._worked_on(session),
            ),
        )

    async def _watch_idle(self, process: AcpProcess) -> None:
        """End a process whose sessions have all been idle for a while."""
        limit = self._idle_exit_seconds if self._idle_exit_seconds is not None else self._timeouts().idle_exit
        loop = asyncio.get_running_loop()
        while not process.retiring:
            await asyncio.sleep(min(_IDLE_POLL_SECONDS, max(0.05, limit / 4)))
            if any(session.busy for session in process.sessions.values()):
                process.idle_since = None
                continue
            if process.idle_since is None:
                process.idle_since = loop.time()
                continue
            if loop.time() - process.idle_since < limit:
                continue
            # From here on it takes no new session; one asked for meanwhile
            # goes to a new process.
            self._retire_apart(process)
            return

    def _retire_apart(self, process: AcpProcess) -> None:
        """Take a process out of those that are handed sessions, and end it whoever waits for that (``_retiring``)."""
        process.retiring = True
        if self._processes.get(process.key) is process:
            del self._processes[process.key]
        task = asyncio.ensure_future(self._retire(process))
        self._retiring.add(task)
        task.add_done_callback(self._retiring.discard)

    async def _retire(self, process: AcpProcess) -> None:
        """Close a process's sessions and end it."""
        close_seconds = self._timeouts().close
        process.retiring = True
        if process.watcher is not None and process.watcher is not asyncio.current_task():
            process.watcher.cancel()
        closes = [self._close_session(session) for session in list(process.sessions.values())]
        try:
            if closes:
                # Shielded: whoever waits here being cancelled must not cancel the closes.
                await asyncio.shield(asyncio.gather(*closes, return_exceptions=True))
        finally:
            # Also when this was cancelled: nobody else ends the process.
            await asyncio.shield(process.connection.close(close_seconds))

    # -- the agent speaks -------------------------------------------------

    def _on_notification(self, process: AcpProcess, method: str, params: dict[str, Any]) -> None:
        if method == QUOTA_UPDATE and self._accounts is not None and self._kind is not None:
            # What is left of the account's quota, told as it works.
            told = asyncio.ensure_future(self._tell_accounts(
                self._accounts.note_quota(self._kind.id, self._account_in(process.key), params)
            ))
            self._closing_quietly.add(told)
            told.add_done_callback(self._closing_quietly.discard)
            return
        if method != "session/update":
            return
        session = process.by_agent_id.get(str(params.get("sessionId") or ""))
        update = params.get("update")
        if session is None or not isinstance(update, dict):
            # Of no session (yet): a load replaying what was said is not told again.
            return
        self._on_update(session, update)

    def _emit_raw(self, session: AcpSession, event: dict[str, Any]) -> None:
        """Send an event the protocol's classes do not have yet, or one with keys they do not have yet.

        The events and keys the session journal adds (``thinking``, ``plan``,
        ``notice``; ``tool_kind`` and the others on ``tool_start`` and
        ``tool_end``) are sent by their names as that work settled them. A
        host that does not know one passes it by.
        """
        event = {**event, "session_id": session.id, "seq": session.seq}
        session.seq += 1
        self._deliver(event)

    def _on_update(self, session: AcpSession, update: dict[str, Any]) -> None:
        """Tell what an agent said in a session as the runtime's events (``updates.py``)."""
        from nekopower.acp import updates

        kind = update.get("sessionUpdate")
        if kind in _AT_WORK:
            self._heard(session)
        elif kind in ("tool_call", "tool_call_update"):
            call_id = str(update.get("toolCallId") or "")
            if not session.in_turn:
                session.past_calls.add(call_id)
            elif kind == "tool_call":
                # A call that begins now, though its id may have been another's in a turn before
                # (or was told of between two, and is known since).
                session.past_calls.discard(call_id)
                session.prompt_calls.add(call_id)
            if not self._of_an_earlier_turn(session, call_id):
                self._heard(session, acts=True)
        if kind == "agent_message_chunk":
            text = updates.chunk_text(update)
            if not text or session.turned_away:
                return
            message_id = str(update.get("messageId") or "")
            if message_id or session.last_message_id:
                same_reply = bool(message_id) and message_id == session.last_message_id
            else:
                # Without ids a reply goes on until a tool is called.
                same_reply = session.reply_open
            session.last_text = session.last_text + text if same_reply else text
            session.last_message_id = message_id
            session.reply_open = True
            # A blank line keeps two replies apart where the host joins the pieces of a run.
            delta = text if same_reply or not session.spoke else f"\n\n{text}"
            session.spoke = True
            self._emit(session, protocol.TextEvent(session_id=session.id, delta=delta))
        elif kind == "agent_thought_chunk":
            text = updates.chunk_text(update)
            if text:
                self._emit_raw(session, {"type": "thinking", "delta": text})
        elif kind in ("tool_call", "tool_call_update"):
            self._on_tool_update(session, update)
        elif kind in ("plan", "plan_update", "plan_removed"):
            changed = updates.plan_update(update)
            if changed is None:
                return
            plan_id, steps = changed
            if steps is None:
                if session.plans.pop(plan_id, None) is None:
                    return
            else:
                session.plans[plan_id] = steps
            # The whole list each time: of every plan the session has.
            self._emit_raw(session, {"type": "plan", "steps": [step for plan in session.plans.values() for step in plan]})
        elif kind in ("current_mode_update", "config_option_update"):
            mode = updates.mode_of(update)
            if mode is None or mode == session.mode:
                return
            session.mode = mode
            cautious = self._kind.cautious.modes if self._kind is not None else ()
            # Out of its most careful mode, it may ask about less than before.
            level = "warn" if cautious and mode not in cautious else "info"
            self._emit_raw(session, {"type": "notice", "code": "mode_changed", "level": level, "params": {"mode": mode}})
        elif kind == "subagent_update":
            title = update.get("title")
            params = {"name": title} if isinstance(title, str) and title else {}
            self._emit_raw(session, {"type": "notice", "code": "helpers", "level": "info", "params": params})
        elif kind == "notice":
            said = update.get("message") or update.get("text") or update.get("content")
            detail = updates.chunk_text({"content": said}) if isinstance(said, Mapping) else str(said or "")
            self._emit_raw(session, {"type": "notice", "code": "agent_notice", "level": "info", "detail": detail[:2000]})
        elif kind == "usage_update":
            session.context = updates.context_of(update) or session.context
            self._tell_context(session)
        elif kind == "session_info_update":
            # Of a turn that goes on only: between two it holds nothing up, and one that is being stopped may be
            # over for the host by now, which would begin another for it.
            if (
                session.in_turn and not self._stopping(session) and self._kind is not None
                and updates.is_retrying(update, self._kind.says_retrying)
            ):
                self._tell_retrying(session)

    def _tell_context(self, session: AcpSession) -> None:
        """Tell how full the context of a session is, where that is not as it was told last.

        While a turn is under way, only once it moved by a hundredth of
        what there is: an agent says it with every request, and each time
        it is told is a row of the ledger.
        """
        if session.context is None or session.context == session.context_told:
            return
        used, window = session.context
        if session.in_turn and session.context_told is not None:
            before, of = session.context_told
            if of == window and abs(used - before) * _CONTEXT_STEPS < window:
                return
        session.context_told = session.context
        self._emit(session, protocol.ContextEvent(session_id=session.id, used=used, window=window))

    def _tell_retrying(self, session: AcpSession) -> None:
        """Tell that a request of the agent did not go through and it tries again by itself, once until it does something else.

        It says so with every try, for as long as it takes, and each time it
        is told is a row of the ledger. Where nothing was told since the last
        time, it is still at that.
        """
        if session.seq == session.retrying_told:
            return
        self._emit(session, protocol.RetryingEvent(session_id=session.id))
        session.retrying_told = session.seq

    def _on_tool_update(self, session: AcpSession, update: dict[str, Any]) -> None:
        from nekopower.acp import updates

        call_id = str(update.get("toolCallId") or "")
        if not call_id or call_id in session.ended_calls:
            # (What an ended call says after its end was told is not another call.)
            return
        session.reply_open = False
        facts = session.calls.get(call_id)
        if facts is None:
            facts = session.calls[call_id] = CallFacts()
            if session.in_turn:
                session.prompt_calls.add(call_id)
        facts.merge(update)
        session.tool_calls[call_id] = (facts.shown_name, facts.raw_input)
        status = update.get("status")
        if not unsaid(facts) or status not in (None, "pending") or update.get("content"):
            # Told of once what it is given is known, and at the latest as it runs.
            self._announce(session, call_id, facts)
        text = updates.tool_text(update)
        if status in ("completed", "failed"):
            # What it showed and gave back over all its updates, the last that said so of each.
            whole = {"content": facts.content or [], "rawOutput": facts.raw_output}
            text = updates.tool_text(whole)
            session.prompt_calls.discard(call_id)
            session.ended_calls.add(call_id)
            session.calls.pop(call_id, None)
            session.tool_calls.pop(call_id, None)
            session.shown.pop(call_id, None)
            denied = call_id in session.denied
            session.denied.discard(call_id)
            ended = protocol.dump(
                protocol.ToolEndEvent(
                    session_id=session.id, tool_call_id=call_id, tool_name=facts.told,
                    is_error=status == "failed", text=text,
                )
            )
            ended.pop("seq", None)
            ended.pop("session_id", None)
            extra: dict[str, Any] = {}
            files = updates.files_of(whole, facts.kind)
            if files:
                extra["files"] = files
            exit_code = updates.exit_code_of(facts.raw_output)
            if exit_code is not None:
                extra["exit_code"] = exit_code
            if denied:
                extra["denied"] = True
            self._emit_raw(session, {**ended, **extra})
        elif updates.has_content(update):
            # What it shows is whole each time; what is told is what was added to it.
            before = session.shown.get(call_id, "")
            session.shown[call_id] = text
            if text.startswith(before) and len(text) > len(before):
                self._emit(
                    session,
                    protocol.ToolUpdateEvent(
                        session_id=session.id, tool_call_id=call_id, tool_name=facts.told, text=text[len(before):],
                    ),
                )

    def _announce(self, session: AcpSession, call_id: str, facts: CallFacts) -> None:
        """Tell the host of a call, once: by the name it goes by, with what it is given."""
        from config.prompts.prompts_nekopower_dsh import HOST_SERVICE
        from nekopower.acp import updates

        if facts.told:
            return
        facts.told = host_name_of(facts, HOST_SERVICE, OWN_TOOLS)
        started = protocol.dump(
            protocol.ToolStartEvent(
                session_id=session.id, tool_call_id=call_id, tool_name=facts.told,
                args=updates.tool_arguments(facts.raw_input),
            )
        )
        started.pop("seq", None)
        started.pop("session_id", None)
        self._emit_raw(session, {
            **started,
            "tool_kind": updates.tool_kind(facts.kind),
            "title": facts.title or None,
            "locations": updates.locations_of({"locations": facts.places}),
        })

    async def _on_request(self, process: AcpProcess, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        from nekopower.acp.permissions import CANCELLED, answer, requests_of

        if method != "session/request_permission":
            raise AcpError(METHOD_NOT_FOUND, f"{method} is not supported")
        session = process.by_agent_id.get(str(params.get("sessionId") or ""))
        options = params.get("options")
        call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        call_id = str(call.get("toolCallId") or "")
        if session is not None and not self._of_an_earlier_turn(session, call_id):
            self._heard(session, acts=True)
            # A call of this turn from here on, also where it is told of in no other way (before the next).
            (session.prompt_calls if session.in_turn else session.past_calls).add(call_id)
        if session is None or self._stopping(session):
            return dict(CANCELLED)
        task = asyncio.current_task()
        assert task is not None
        session.asks.add(task)
        self._rest(session)
        try:
            # What it was announced with, and what the request says of it now.
            facts = CallFacts()
            known = session.calls.get(call_id)
            if known is not None:
                facts.merge({
                    "title": known.title, "name": known.name, "kind": known.kind,
                    "locations": [{"path": path} for path in known.locations], "rawInput": known.raw_input,
                })
            facts.merge(call)
            if known is not None and not known.told:
                # Told of before the user is asked about it.
                known.merge(call)
                self._announce(session, call_id, known)
            while session.limit_asked is not None and not session.limit_asked.done():
                # The commission waits for the user to say whether it may go on.
                await asyncio.shield(session.limit_asked)
            if self._stopping(session):
                return dict(CANCELLED)
            # Allowed only if every one of them is: a call that touches several files is asked about for each.
            allowed = True
            for request in requests_of(facts, session.spec.workdir, own_tools=self._own_tools(session)):
                if "decide_permission" not in self._host.capabilities:
                    allowed = request.get("default") == "allow"
                else:
                    reply = await self._host.call(session.id, "decide_permission", request)
                    if self._stopping(session):
                        return dict(CANCELLED)
                    allowed = reply.get("allow") is True
                if not allowed:
                    break
            if not allowed:
                session.refused_in = session.turn
                if call_id:
                    session.denied.add(call_id)
            return answer(options, allowed)
        except asyncio.CancelledError:
            if self._stopping(session):
                # The run was stopped while the user was being asked.
                return dict(CANCELLED)
            raise
        except Exception:  # noqa: BLE001 - a failing approver must fail closed
            logger.warning("deciding a permission for a %s session failed", self._name, exc_info=True)
            return answer(options, False)
        finally:
            session.asks.discard(task)
            self._back_at_work(session)

    # -- how much work a commission takes ---------------------------------

    @staticmethod
    def _stopping(session: AcpSession) -> bool:
        """Whether the turn under way is being stopped: what it asks is answered ``cancelled``."""
        return session.aborting or session.closing is not None or session.cut

    def _limits_work(self, session: AcpSession) -> bool:
        """Whether how long a commission works and how many messages it gets are limited (``limits.py``): where its tokens are not told."""
        if self._kind is None or "budget" not in self._host.capabilities:
            return False
        from nekopower.acp.provider import capabilities_of

        return not spending_of(self._kind.id, session.spec.account, capabilities_of(self._kind)).counted

    def _rest(self, session: AcpSession) -> None:
        if session.meter is not None:
            session.meter.rest(asyncio.get_running_loop().time())

    def _back_at_work(self, session: AcpSession) -> None:
        """At work again, where a turn is under way and nobody is being asked anything."""
        if (session.meter is not None and session.in_turn and not session.asks
                and (session.limit_asked is None or session.limit_asked.done())):
            session.meter.work(asyncio.get_running_loop().time())
            self._wind_clock(session)

    def _tell_work(self, session: AcpSession) -> None:
        """Tell what the commission took so far, for the host to keep with it: after each turn, and as the user allows more."""
        if session.meter is not None:
            told = session.meter.told(asyncio.get_running_loop().time())
            self._emit(session, protocol.WorkEvent(session_id=session.id, **told))

    def _tell_after_turn(self, session: AcpSession) -> None:
        """Tell what a turn that is over came to, however it ended, before its end is told."""
        if self._sessions.get(session.id, session) is not session:
            # Another session has that id by now, and may be at another commission.
            return
        self._tell_work(session)
        self._tell_context(session)

    def _wind_clock(self, session: AcpSession) -> None:
        """Wake when the time a commission may work is up, while a turn is under way."""
        if session.clock is not None and not session.clock.done():
            return
        if session.meter is None or not session.meter.limits_time:
            return
        session.clock = asyncio.ensure_future(self._watch_time(session))

    def _rewind_clock(self, session: AcpSession) -> None:
        """The time a commission may work changed: a clock asleep until the time that was left is wound anew."""
        clock = session.clock
        if clock is not None and clock is not asyncio.current_task():
            clock.cancel()
            session.clock = None
        if session.in_turn:
            self._wind_clock(session)

    async def _watch_time(self, session: AcpSession) -> None:
        loop = asyncio.get_running_loop()
        try:
            while session.in_turn and session.meter is not None and session.closing is None:
                left = session.meter.left(loop.time())
                if left is None:
                    return
                if left > 0 or session.meter.since is None:
                    # Not at work (being asked) counts nothing: looked at again a while later.
                    await asyncio.sleep(max(0.05, left if left > 0 else _IDLE_POLL_SECONDS))
                    continue
                # From here this is no longer the session's clock: the turn it goes on
                # in, once the user answered, winds one of its own.
                if session.clock is asyncio.current_task():
                    session.clock = None
                if not await self._limit_reached(session, "time"):
                    return
        finally:
            if session.clock is asyncio.current_task():
                session.clock = None

    async def _limit_reached(self, session: AcpSession, measure: "Measure | Literal['tokens']") -> bool:
        """Ask the host whether a commission that reached a limit may go on; returns whether it may.

        The agent cannot be paused: a turn under way is stopped before the
        user is asked, so that it does nothing meanwhile, and nothing more is
        sent until the answer is in. Allowed, it gets as much again and is
        told to go on (``ACP_WORK_GO_ON``) where a turn was stopped. Refused,
        it is given one more turn to hand over what it has (``_wind_up``).
        Asked once at a time.

        ``tokens``: of a session that uses the host's model, which the host
        counts itself (``_may_ask``): it has no meter here.
        """
        from config.prompts.prompts_nekopower_acp import ACP_WORK_GO_ON

        meter = session.meter
        if meter is None and measure != "tokens":
            return True
        loop = asyncio.get_running_loop()
        if session.limit_asked is not None and not session.limit_asked.done():
            await asyncio.shield(session.limit_asked)
            return not session.winding_up and session.closing is None and not session.aborting
        asked = session.limit_asked = loop.create_future()
        if meter is not None:
            meter.rest(loop.time())
        process = session.process
        cut = session.in_turn and process is not None and process.connection.alive
        # The turn it stops: one stopped meanwhile (``abort``) does not go on, though its run is over by the answer.
        asked_in = session.turn
        if cut:
            session.cut = True
            for task in list(session.asks):
                task.cancel()
            process.connection.notify("session/cancel", {"sessionId": session.agent_id})
        try:
            if cut:
                # Asked once the turn has stopped: a while at most, an agent may be slow to.
                deadline = loop.time() + self._timeouts().close
                while session.in_turn and loop.time() < deadline:
                    await asyncio.sleep(0.05)
                if session.in_turn and process.connection.alive:
                    # It does not stop when told to: its process is ended, and its sessions with it
                    # (taken up later, where it can be). Nobody is asked about work it would go on with.
                    logger.warning("%s did not stop its turn when told to; its process is ended", self._name)
                    await asyncio.to_thread(process.connection.kill)
                    return False
            if self._past(session):
                # Its process went while it was being stopped: nobody is asked about it.
                return False
            try:
                if meter is None:
                    # Now the user is asked; no request waits for the answer. None but these two is that more may be used.
                    reply = await self._host.call(session.id, "budget", {"forwarded": True, "ask": True})
                    said = reply if isinstance(reply, Mapping) else {}
                    reply = {**said, "allow": said.get("stop") is not True and not said.get("notice")}
                else:
                    reply = await self._host.call(session.id, "budget", {
                        "work": {
                            "measure": measure,
                            "used": meter.used(measure, loop.time()),
                            "more": meter.step(measure),
                        },
                    })
            except Exception:  # noqa: BLE001 - more is allowed by an answer only
                logger.warning("asking whether a %s commission may go on failed", self._name, exc_info=True)
                reply = {}
            reply = reply if isinstance(reply, Mapping) else {}
            if self._past(session):
                # Its process went, or it was given up, while the user was asked: the answer
                # is for nobody now (another session of the same id may be at work).
                return False
            if session.aborting or session.closing is not None or (cut and session.stopped_upto >= asked_in):
                # Stopped, or closed, while the user was asked: nothing more is sent.
                return False
            notice = reply.get("notice")
            if isinstance(notice, str) and notice:
                self._wind_up(session, notice)
                return False
            if reply.get("allow") is not True:
                # Stopped by the host, or no answer to be had (the commission is gone, the call failed).
                await self.abort(session.id)
                return False
            if meter is not None:
                meter.allow_more(measure, loop.time())
                self._tell_work(session)
            # Allowed more (a new round, say, after a refusal before): it is at work again, not handing over.
            session.winding_up = False
            if cut and not session.spec.resume_only:
                # (Nothing is said for the host in a session of the user's own: the user says how it goes on.)
                self._queue_own(session, ACP_WORK_GO_ON, origin=asked_in)
            return True
        finally:
            # Only now: what was queued above is there when the run looks.
            if not asked.done():
                asked.set_result(None)
            self._back_at_work(session)

    def _wind_up(self, session: AcpSession, notice: str) -> None:
        """The user allowed no more: stop the turn, and give the session one more to hand over in.

        Nothing queued is dropped: a result that came in late, or what the
        user said meanwhile, is part of what it hands over from.
        """
        from config.nekopower_settings import ACP_WORK_WIND_UP_SECONDS

        meter = session.meter
        session.winding_up = True
        if session.spec.resume_only:
            # A session of the user's own: it is stopped, and nothing is said in it for the host.
            stopping = asyncio.ensure_future(self.abort(session.id))
            self._closing_quietly.add(stopping)
            stopping.add_done_callback(self._closing_quietly.discard)
            return
        if meter is not None:
            now = asyncio.get_running_loop().time()
            meter.allow_more("time", now, float(ACP_WORK_WIND_UP_SECONDS))
            meter.allow_more("messages", now, 1)
            # Less time than before, likely: the clock wakes by what is left now.
            self._rewind_clock(session)
        # What is queued goes with it (a late result, what the user said, also what comes before it is sent):
        # the notice is the turn's last word.
        self._queue_own(session, notice, last=True)
        process = session.process
        if session.in_turn and process is not None and process.connection.alive:
            session.cut = True
            for task in list(session.asks):
                task.cancel()
            process.connection.notify("session/cancel", {"sessionId": session.agent_id})

    async def _admit(self, session: AcpSession) -> bool:
        """Whether what is queued may be sent to the session as its next turn; counts it where it may.

        What goes in is let in by where it comes from. What the driver says of
        itself goes on from a turn, and was not queued where that turn was
        stopped (``_queue_own``). Before the first turn of a session (one
        taken up included) and before a commission's opening, the host is
        asked whether the commission may be worked on (``_standing``): whether
        the user refused it more, and what it took before, is the host's to
        say (it keeps both), so that no commission is given a fresh allowance
        by being opened again. The rest is counted against the limits
        (``limits.py``).
        """
        opening = any(isinstance(text, _Given) and text.opening for text in session.queue)
        if opening and not self._limits_work(session):
            # Another commission: that the one before it was handing over is nothing to it. (Where the work is
            # limited here, it is begun anew with its count, ``_count_from``.)
            session.winding_up = False
        if self._limits_work(session):
            # (No count: none was begun, or the host could not say whether one may be.)
            unknown = session.turn == 0 or session.meter is None
            if (opening or unknown) and not await self._standing(session):
                return False
        meter = session.meter
        if meter is None:
            return True
        # Both limits: more allowed of one may leave the other reached. Each is asked about once.
        asked: set[str] = set()
        while True:
            over = meter.over(asyncio.get_running_loop().time(), sending=True)
            if over is None or over in asked:
                break
            asked.add(over)
            if not await self._limit_reached(session, over):
                # Refused: what is queued now is the turn it hands over in, if it has one.
                if not session.winding_up or session.closing is not None or session.aborting:
                    return False
                break
        if meter.over(asyncio.get_running_loop().time(), sending=True) is not None:
            return False
        meter.messages += 1
        return True

    async def _standing(self, session: AcpSession) -> bool:
        """Ask the host whether the commission may be worked on; only its plain yes lets it.

        Its count goes on from what the host says it took, in this session
        or in others before it (``took``): one that took nothing begins at
        nothing. One the user allowed no more is stopped (``stop``), or,
        with a turn left to hand over in, told so in the turn that goes now
        (``notice``), with nothing more than that. Where the host could not
        say (it failed, or said nothing), nothing is sent: what the user said
        may be on record where it could not be read. Its count is then let
        go of, so that it is asked again before anything else is sent. Where
        the asking failed, the run ends in an error that says so
        (``_HostUnsure``); where it said nothing, the session is stopped.
        """
        try:
            reply = await self._host.call(session.id, "budget", {"work": {"standing": True}})
        except Exception as exc:  # noqa: BLE001 - not known to be allowed: not sent
            logger.warning("asking about a %s commission's standing failed; it is not sent", self._name, exc_info=True)
            if self._past(session):
                return False
            # Not known to be allowed, whatever comes of the run: the next send asks again.
            self._let_count_go(session)
            if session.aborting or session.closing is not None:
                return False
            # A fault, and told as one: not a stop the user or the host made.
            raise _HostUnsure(f"the host could not say whether the commission may be worked on: {exc}") from exc
        if self._past(session):
            # Its process went, or it was given up, meanwhile: the answer is for nobody now.
            return False
        if session.aborting or session.closing is not None:
            # Stopped, or closed, while the host was asked: nothing comes of its answer, and the next send asks again.
            self._let_count_go(session)
            return False
        if isinstance(reply, Mapping) and reply.get("stop") is not True:
            if reply.get("allow") is True:
                self._count_from(session, reply)
                return True
            notice = reply.get("notice")
            if isinstance(notice, str) and notice:
                self._count_from(session, reply)
                self._wind_up(session, notice)
                # (A session of the user's own has no such turn: it is stopped.)
                return not session.spec.resume_only
        self._let_count_go(session)
        await self.abort(session.id)
        return False

    def _past(self, session: AcpSession) -> bool:
        """Whether a session is no longer this runtime's to act for: its process went, or it was forgotten.

        Anything done for it by id from then on would be done to the session of
        that id now, which may be another one (taken up meanwhile).
        """
        return session.gone or self._sessions.get(session.id) is not session

    @staticmethod
    def _let_count_go(session: AcpSession) -> None:
        """Let go of a commission's count, so that the host is asked again before anything else is sent."""
        if session.clock is not None:
            session.clock.cancel()
            session.clock = None
        # (What it took was told after each turn: the host has it.)
        session.meter = None

    # -- sessions ---------------------------------------------------------

    def _forget(self, session: AcpSession, *, let_go: bool = True) -> None:
        """Give back what a session held. Its agent is not told.

        ``let_go`` False: the agent did not confirm that it let the session
        go; see ``_hold_back``.
        """
        del let_go
        if self._sessions.get(session.id) is session:
            del self._sessions[session.id]
            # By id: only while it is the session of that id. Given back once
            # already, another of the same id may hold them by now.
            self._tools.close(session.id)
            self._endpoint.revoke(session.id)
        process = session.process
        if process is not None:
            if process.sessions.get(session.id) is session:
                del process.sessions[session.id]
            if process.by_agent_id.get(session.agent_id) is session:
                del process.by_agent_id[session.agent_id]
        if session.clock is not None:
            session.clock.cancel()
            session.clock = None
        for task in list(session.asks):
            task.cancel()
        self._stop_asking(session)

    def _abandon(self, session: AcpSession) -> None:
        """Give up a session whose creation failed part way: the agent is told if it knows of it."""
        process = session.process
        if process is not None and session.agent_id and process.connection.alive:
            # What is held back is given to another session only once the agent let this one go.
            held = self._hold_back(session)
            self._forget(session, let_go=False)
            if not self._can_close(process):
                # It keeps it: told now, before another session is given to the process.
                process.holding += 1
                self._end_if_done(process)
            else:
                # Not given another session before the agent said it let this one go (``_close_quietly``).
                self._hold_process(process)
            task = asyncio.ensure_future(self._close_quietly(process, session.agent_id, held))
            self._closing_quietly.add(task)
            task.add_done_callback(self._closing_quietly.discard)
            return
        self._forget(session)

    async def _close_quietly(self, process: AcpProcess, agent_id: str, held: Any) -> None:
        if not self._can_close(process):
            # It has no command for it: the session goes with the process.
            return
        try:
            await process.connection.request("session/close", {"sessionId": agent_id}, timeout=self._timeouts().close)
        except (AcpError, asyncio.TimeoutError):
            # The agent may still hold the session: what is held back stays out of use, and so
            # does the process (held since ``_abandon``).
            self._end_if_done(process)
            return
        self._let_go_of(process)
        self._give_back(process, held)

    def _hold_process(self, process: AcpProcess) -> None:
        """The agent may hold a session that is none of ours (it did not confirm that it let it go, or not yet).

        The process is given no new session (``unreleased``) until it does
        (``_let_go_of``): taking that session up again in it would find it there.
        """
        process.holding += 1

    def _let_go_of(self, process: AcpProcess) -> None:
        """The agent said it let a session go that it was held for (``_hold_process``)."""
        process.holding = max(0, process.holding - 1)

    async def _session(self, session_id: str, command: str, serial: int | None = None) -> AcpSession | None:
        session = self._sessions.get(session_id)
        if session is not None and not session.opening.done():
            # A command sent right after ``start`` waits for the session.
            await asyncio.shield(session.opening)
            session = self._sessions.get(session_id)
        if session is None or session.closing is not None:
            self._reject(session_id, command, f'unknown session "{session_id}"', serial)
            return None
        return session

    async def start(self, spec: protocol.TaskAgentSpec) -> None:
        """Open a session. That it is not opened is told in an event; ``AcpSessionUnread`` alone is raised.

        A host takes the event for the agent's refusal, and may give the
        session to another runtime for good. One whose note cannot be read
        just now is this agent's still: its start failed, and nothing else.
        """
        session_id = spec.session_id
        while True:
            if self._shutdowns:
                self._reject(session_id, "start", "the runtime is shutting down")
                return
            ending = self._ending.get(session_id)
            if ending is not None:
                # The end of its predecessor, whose process went, is told first: it would be taken for this one's.
                await asyncio.wait({ending})
                continue
            current = self._sessions.get(session_id)
            if current is None:
                break
            if current.closing is None:
                self._reject(session_id, "start", f'session "{session_id}" already exists')
                return
            # Its predecessor is closing: the agent must have let go of the
            # session before it is taken up, and ``closed`` precedes the new
            # ``started``. Looked at again afterwards: another start may have
            # waited for the same close, and taken the id first.
            await asyncio.shield(current.closing)
        # Nothing is awaited between the look above and taking the id.
        session = self._session_type(spec=spec, opening=asyncio.get_running_loop().create_future())
        self._sessions[session_id] = session
        self._starting.append(session)
        session.opener = asyncio.ensure_future(self._open(session))
        try:
            resumed, tools = await session.opener
            session.resumed = resumed
            process = session.process
            if self._sessions.get(session_id) is not session or process is None or not process.connection.alive:
                # The process ended while the session's note was being
                # written, say: the session went with it, unannounced.
                raise self.Unavailable(f"the {self._name} process ended while the session was being started")
        except asyncio.CancelledError:
            self._abandon(session)
            current_task = asyncio.current_task()
            if current_task is not None and current_task.cancelling():
                raise
            # Given up by ``shutdown``, not by whoever started it.
            self._reject(session_id, "start", "the runtime is shutting down")
        except AcpSessionUnread:
            self._abandon(session)
            raise
        except AcpUnavailable as exc:
            self._abandon(session)
            self._reject(session_id, "start", str(exc), code=exc.code, params=exc.facts)
        except AcpError as exc:
            self._abandon(session)
            code, params = await self._over_account(session, exc)
            self._reject(session_id, "start", self._refusal(exc, session.spec.account), code=code, params=params)
        except Exception as exc:  # noqa: BLE001 - reported to the host, never raised
            logger.exception("could not start %s session %s", self._name, session_id)
            self._abandon(session)
            self._reject(session_id, "start", f"{type(exc).__name__}: {exc}")
        else:
            if session.process is not None:
                # It is not busy until its work arrives, which takes the
                # host a moment: the process is not to be ended for having
                # been idle before this session came.
                session.process.idle_since = None
            self._emit(session, protocol.StartedEvent(session_id=session_id, resumed=resumed, tools=tools))
            if self._kind is not None and session.previous and not resumed and session.context is None:
                # What was told of its context was of the session it had before: not known of this one yet.
                # (It may have said so already, as it began.)
                self._emit(session, protocol.ContextEvent(session_id=session_id, used=0, window=0))
        finally:
            self._starting = [other for other in self._starting if other is not session]
            session.opener = None
            session.opening.set_result(None)

    def _refusal(self, error: AcpError, account: str | None = None) -> str:
        """What a start the agent refused is reported with."""
        if error.code == _AUTH_REQUIRED and account == _HOST_ACCOUNT:
            # What it says of a model that answers 401, 403 or 429. Nobody signs in to it for that one.
            return (
                f"{self._name} got no answer from the model set in AI Service: see to its settings there, or try again later"
                f" ({error.detail})"
            )
        if error.code == _AUTH_REQUIRED and self._kind is not None:
            # Signing in is done in the agent's own program, never by the host.
            if self._kind.asks_sign_in_offline:
                return (
                    f"{self._name} is not signed in, or cannot reach the network: see to either, then try again"
                    f" ({error.detail})"
                )
            return f"{self._name} is not signed in: sign in with its own program, then try again ({error.detail})"
        return f"{self._name} refused the session: {error.detail}"

    async def _open(self, session: AcpSession) -> tuple[bool, list[str]]:
        """Create or take up a session's session in the agent; returns whether it was taken up, and its host tools."""
        timeouts = self._timeouts()
        spec = session.spec
        reason = self._unsupported(spec)
        if reason is not None:
            raise self.Unavailable(reason)
        known = await asyncio.to_thread(self._read_session_note, spec.session_dir)
        if spec.resume_only and (known is None or known.get("session") != spec.resume_only):
            # Which session of the agent it is stands in the ledger, and not only in the note.
            known = {"session": spec.resume_only, "workdir": spec.workdir}
        resumable = bool(
            known and isinstance(known.get("session"), str) and _same_directory(str(known.get("workdir") or ""), spec.workdir)
        )
        # Nothing is awaited between getting the process and putting the
        # session into it: a process without a session may be ended for
        # being idle at any moment.
        process = await self._ensure_process(self._process_key(spec))
        self._seat(session, process, known if resumable else None)
        session.process = process
        process.sessions[session.id] = session
        if self._kind is not None and self._kind.opens_unsigned and spec.account != _HOST_ACCOUNT:
            await self._must_be_signed_in(session)
        if spec.resume_only and not (resumable and self._can_take_up(process)):
            raise self.Unavailable(f"{self._name} cannot take this session up again", code="outside_not_taken_up")
        tools = self._open_tools(session)
        servers = self._mcp_servers(session, tools)
        connection = process.connection
        resumed = False
        answer: Any = None
        if known is not None:
            session.previous = tuple(item for item in _listed(known.get("previous")) if isinstance(item, str))
        if resumable and known is not None and self._can_take_up(process):
            try:
                # Not yet known by the agent's id: what a load replays is of no session here, and not told.
                answer = await self._take_up(process, session, known["session"], servers)
            except AcpClosed:
                raise
            except AcpError as exc:
                if not self._gone(exc):
                    # The agent may well have the session: starting another would
                    # leave that one behind for good, with what was said in it.
                    raise
                if spec.resume_only:
                    # The user asked for that session, and no other.
                    raise self.Unavailable(
                        f"{self._name} has no such session any more: {exc.detail}", code="outside_gone",
                    ) from exc
                # Its record is gone (the agent was installed anew, say): it starts
                # over. The id is kept, for whatever the agent still holds of it.
                logger.info("%s session of %s cannot be taken up (%s); starting a new one", self._name, session.id, exc.message)
                session.previous = (*session.previous, known["session"])
            else:
                session.agent_id = known["session"]
                resumed = True
        elif known is not None and isinstance(known.get("session"), str):
            # Its working directory is another now, or the agent cannot take
            # sessions up: that session is left behind.
            session.previous = (*session.previous, known["session"])
        if not resumed:
            answer = await connection.request(
                "session/new", {"cwd": spec.workdir, "mcpServers": servers, **self._session_meta()},
                timeout=timeouts.request,
            )
            agent_id = answer.get("sessionId") if isinstance(answer, dict) else None
            if not isinstance(agent_id, str) or not agent_id:
                raise self.Unavailable(f"{self._name} created a session without an id")
            session.agent_id = agent_id
        process.by_agent_id[session.agent_id] = session
        noted = known.get("reported") if known is not None else None
        if isinstance(noted, dict) and noted.get("commission", "") == spec.commission_id:
            # Of the commission, which goes on here though the agent's session may be another now.
            session.reported = _untold(noted)
        if resumed and known is not None:
            # (One begun anew was promised none of it.)
            session.owed = [
                _Own(item["text"], 0, what=item["tool"], failed=item["failed"] if type(item.get("failed")) is int else None)
                for item in _listed(known.get("late"))
                if isinstance(item, dict) and isinstance(item.get("text"), str) and isinstance(item.get("tool"), str)
            ]
        await self._session_opened(session, answer)
        # Told what the host tells this commission when it began, if the agent
        # took its first message then. It may not have: the session can have
        # been closed before any work was given to it.
        session.briefed = resumed and known is not None and known.get("briefed") is True
        # Noted only now that the session is ready: one whose start fails
        # part way is closed and leaves no note behind.
        await self._note(session)
        if self._accounts is not None and self._kind is not None and spec.account != _HOST_ACCOUNT:
            # (The host's model is also taken where nothing else can be: that the user means it to be
            # used, only the host knows, ``FamiliarAccounts.note_named``.)
            await self._tell_accounts(self._accounts.note_used(self._kind.id, spec.account or _OWN_ACCOUNT))
        return resumed, tools

    # -- texts ------------------------------------------------------------

    def _first_message(self, session: AcpSession, work: str) -> str:
        """Return the first message of a session: what the host tells it, then the work."""
        from config.prompts.prompts_nekopower import USER_LANGUAGE_GUIDANCE
        from config.prompts.prompts_nekopower_acp import ACP_FIRST_MESSAGE, ACP_HOST_TOOLS_SECTION
        from nekopower.runtime.prompt import strip_system_prompt_boundary

        spec = session.spec
        parts = []
        if spec.instructions:
            instructions = (
                strip_system_prompt_boundary(spec.instructions) if spec.instructions_encoded else spec.instructions
            )
            if instructions:
                parts.append(instructions)
        if self._tools.names(session.id):
            parts.append(ACP_HOST_TOOLS_SECTION)
        if not parts:
            return work
        # The language itself is named in the message that opens each commission.
        parts.append(USER_LANGUAGE_GUIDANCE)
        return ACP_FIRST_MESSAGE.replace("<<INSTRUCTIONS>>", "\n\n".join(parts)).replace("<<WORK>>", work)

    def _session_note(self, session: AcpSession) -> dict[str, Any]:
        """What a session directory notes of the agent's session (design ``02``, section 10)."""
        process = session.process
        launch_version = ""
        if process is not None and process.agent is not None:
            launch_version = process.agent.agent_version
        late = [
            {"tool": text.what, "text": str(text), **({"failed": text.failed} if text.failed is not None else {})}
            for text in session.owed
        ]
        return {
            "runtime": self._name,
            "session": session.agent_id,
            "workdir": session.spec.workdir,
            "version": launch_version,
            "briefed": session.briefed,
            "previous": list(session.previous),
            **({"account": session.spec.account} if session.spec.account else {}),
            **({"late": late} if late else {}),
            **({"reported": reported} if (reported := self._reported_note(session)) is not None else {}),
        }

    async def _note(self, session: AcpSession) -> None:
        """Write the note that ties a session directory to the agent's session."""
        # Waited for also when this is cancelled (``shutdown`` giving up a
        # start): a note written late would replace what came after it. For
        # the same reason one begun earlier is waited for, and only then is
        # what this one says put together: a close gives up on a turn that
        # takes too long, and that may still be writing its own.
        async with session.note_lock:
            if session.note_over:
                return
            session.note_behind, reported = True, session.reported
            await to_thread_through_cancellation(
                _write_note, session.spec.session_dir, self._session_note(session), lambda: not session.note_over
            )
            # (It may have reported while that was written: the note is of before that then.)
            session.note_behind = session.reported is not reported

    async def _note_turn(self, session: AcpSession) -> None:
        """Write the note at the end of a turn; the process going meanwhile is told of only after (``_on_process_gone``)."""
        session.noting = True
        try:
            await self._note_briefed(session)
        finally:
            session.noting = False

    async def _note_briefed(self, session: AcpSession) -> None:
        try:
            await self._note(session)
        except Exception:  # noqa: BLE001 - whatever it is, what comes after it (the end being told, say) is not held up
            # Taken up, it is told once more.
            logger.warning("the note of %s session %s could not be written", self._name, session.id, exc_info=True)

    async def _note_last(
        self, session: AcpSession, run: asyncio.Task[None] | None = None, *, until: float | None = None,
    ) -> None:
        """Write the note of a session that is over, once its ``run`` is, for as long as a close may take at most (or ``until`` then).

        A disk that does not answer keeps nobody waiting for the end, nor the
        session from being taken up again. What is not written by then is
        given up: put in place later, it would replace what the session
        taken up since has written.
        """

        async def note() -> None:
            if run is not None:
                # What it was at is counted, or owed, as it ends; it may be at a note itself.
                await asyncio.wait({run})
            await self._note_briefed(session)

        seconds = self._timeouts().close if until is None else max(0.0, until - asyncio.get_running_loop().time())
        noting = asyncio.ensure_future(note())
        try:
            await asyncio.wait({noting}, timeout=seconds)
        finally:
            if not noting.done():
                session.note_over = True
                noting.cancel()
                logger.warning("the note of %s session %s was not written in time; it is given up", self._name, session.id)

    def _queue(
        self, session: AcpSession, text: str, *, human: bool = False, opening: bool = False,
        images: Sequence[Any] | None = (), serial: int | None = None,
    ) -> None:
        # Numbered as it is given, like the host numbers what it sends: a
        # text that is dropped before the agent has it leaves its number unused.
        session.given += 1
        given = self._given_type(text, session.given, human)
        given.opening = opening
        given.serial = serial
        if images:
            given.images = tuple(images)
        self._mark_given(session, given, human=human, opening=opening)
        session.queue.append(given)
        # A run that waits for late results goes on with it at once (``_await_late``).
        self._wake(session)
        if session.run is None:
            session.aborting = False
            session.run = asyncio.ensure_future(self._run(session))

    def _queue_own(
        self, session: AcpSession, text: str, *, origin: int | None = None, last: bool = False,
    ) -> None:
        """Queue a text the driver sends of itself (a late result, the word to go on or to hand over).

        Not numbered: the host numbers what it sends, and counts the agent's
        ``taken`` against that. A text of the driver's own taking a number
        would make every later one of the host's look taken one too early.

        ``origin``: for what came of an earlier turn (a late result), that turn.
        One that goes on from a turn the session was stopped in, or before it,
        is not sent now: a stopped session is set going again only by what
        the host sends it, and a late result goes with that (``_owe``).
        Without one it belongs to the turn being let in now (the word to go
        on, or to hand over).
        """
        if self._past(session):
            logger.info("%s session %s is over: what the driver would send of itself is not sent", self._name, session.id)
            return
        own = text if isinstance(text, _Own) else _Own(text, session.turn if origin is None else origin, last)
        if own.what and session.winding_up and not any(getattr(text, "last", False) for text in session.queue):
            # It handed over, or is at it: what comes of a call late sets it going no more.
            self._owe(session, own)
            return
        if origin is not None and origin <= session.stopped_upto:
            if own.what:
                self._owe(session, own)
            else:
                logger.info("%s session %s was stopped: the driver's word to go on is not sent", self._name, session.id)
            return
        session.queue.append(own)
        self._wake(session)
        if session.run is None:
            session.aborting = False
            session.run = asyncio.ensure_future(self._run(session))

    async def _await_late(self, session: AcpSession) -> None:
        """Wait for one of the calls of the host's tools the agent was told go on, for more to be queued, or for the session to be stopped or closed.

        Its result comes in queued (``_on_late_result``): the run goes on
        with it. Not counted as work: the agent is not at it.
        """
        late = self._tools.late(session.id)
        if not late or session.queue or session.aborting or session.closing is not None or session.winding_up or session.gone:
            # (Its turn to hand over in is over: the host settles the commission now.)
            return
        session.waking = asyncio.get_running_loop().create_future()
        try:
            await asyncio.wait([*late, session.waking], return_when=asyncio.FIRST_COMPLETED)
        finally:
            session.waking = None

    @staticmethod
    def _wake(session: AcpSession) -> None:
        """End a wait for late results (``_await_late``)."""
        if session.waking is not None and not session.waking.done():
            session.waking.set_result(None)

    def _owe(self, session: AcpSession, text: _Own, *, told: bool = True) -> None:
        """Keep a late result for the next text the host sends: the session was stopped, or handed over, or its turn went wrong, first.

        It sets nothing going itself. What the call did stands where the host
        keeps it; the agent was told its result would come, and not to call
        again meanwhile, so it is to get it once it is at work again, in
        whatever process (``_session_note``). ``told``: with a ``notice``.
        """
        session.owed.append(text)
        logger.info("%s session %s is past it: what came of %s late waits for the next message", self._name, session.id, text.what)
        if told:
            self._emit_raw(session, {
                "type": "notice", "code": "late_result_held", "level": "info",
                "params": {"tool": text.what},
                "detail": f"{text.what} finished late; its result goes with the next message",
            })

    def _stop_late(self, session: AcpSession) -> None:
        """Before a session is let go of: keep the late results it waits to be sent, and stop the calls still under way.

        Stopped with the session, those have no result any more: the agent is told that instead.
        """
        from config.prompts.prompts_nekopower_acp import ACP_TOOL_CUT_OFF

        waiting, session.queue = session.queue, []
        for text in waiting:
            if isinstance(text, _Own) and text.what:
                self._owe(session, text, told=False)
            else:
                session.queue.append(text)
        if self._sessions.get(session.id) is not session:
            return
        done, cut_off = self._tools.take_late(session.id)
        for tool, result, origin in done:
            self._owe(session, _late_result(tool, result, origin if origin is not None else session.turn), told=False)
        # From here none of them can come in after all; nor is the agent told of one more, its limit
        # being up while the last note is written, that its result comes later.
        self._tools.close(session.id)
        for tool in cut_off:
            self._owe(session, _Own(ACP_TOOL_CUT_OFF.replace("<<TOOL>>", tool), session.turn, what=tool), told=False)

    async def _keep_owed(self, session: AcpSession, *, until: float | None = None) -> None:
        """Note what the agent of a session about to be let go of is owed, for when it is taken up.

        Also that it is owed nothing any more, where noting that failed: it
        would be sent once more what it has.
        """
        self._stop_late(session)
        if session.owed or session.note_behind:
            await self._note_last(session, until=until)

    def _drop_queue(self, session: AcpSession, *, told: bool = True) -> None:
        """Drop what is queued for the session, but for a late result among it, which is kept (``_owe``)."""
        dropped, session.queue = session.queue, []
        for text in dropped:
            if isinstance(text, _Own) and text.what:
                self._owe(session, text, told=told)

    async def _may_go_on_without(self, session: AcpSession) -> bool:
        """Whether an agent that ended its turn because something was not allowed is told to go on without that.

        Not after ``ACP_REFUSED_TURNS_LIMIT`` such turns in a row with nothing
        from the host in between: it gets nowhere, and each turn costs the
        user of theirs. The host puts the commission down as stuck then, tells
        the user so, and closes the session (``budget`` with
        ``refused_turns``). Where something was said to the session meanwhile
        it goes on. Where the host cannot be told, the run ends in an error
        that says why: what stopped is never left without a word.
        """
        from config.nekopower_settings import ACP_REFUSED_TURNS_LIMIT

        limit = int(ACP_REFUSED_TURNS_LIMIT or 0)
        if limit <= 0 or session.refused_turns < limit or any(isinstance(text, _Given) for text in session.queue):
            return True
        why = f"{session.refused_turns} turns in a row ended because something it asked for was not allowed"
        if "budget" not in self._host.capabilities:
            raise _HostUnsure(why)
        try:
            reply = await self._host.call(session.id, "budget", {
                "work": {"refused_turns": session.refused_turns, "inputs": session.given},
            })
        except Exception as exc:  # noqa: BLE001 - told as a fault below, not passed over
            logger.warning("telling that a %s commission gets nowhere failed", self._name, exc_info=True)
            if self._past(session) or session.aborting or session.closing is not None:
                return False
            raise _HostUnsure(why) from exc
        if self._past(session) or session.aborting or session.closing is not None:
            return False
        if isinstance(reply, Mapping) and reply.get("allow") is True:
            return True
        await self.abort(session.id)
        return False

    def _say_taken(self, session: AcpSession, numbers: list[int]) -> None:
        """Say of the texts with these numbers that the agent has them in its conversation; one ``taken`` each."""
        for number in numbers:
            self._emit(
                session,
                protocol.TakenEvent(session_id=session.id, inputs=number),
            )

    async def _run(self, session: AcpSession) -> None:
        """Send what is queued, turn after turn, until nothing is left; then announce the end."""
        process = session.process
        assert process is not None
        reason: protocol.EndReason = "completed"
        error: str | None = None
        code: str | None = None
        params: dict[str, Any] = {}
        stop_reason: str | None = None
        session.spoke = False
        session.last_text = ""
        session.last_message_id = ""
        session.reply_open = False
        session.unanswered = []
        self._run_starting(session)
        try:
            while session.queue and not session.aborting and session.closing is None and not session.gone:
                try:
                    admitted = await self._admit(session)
                except _HostUnsure as exc:
                    # Nothing is sent, and what was queued goes with the run (it is not tried again of itself).
                    reason, error = "error", str(exc)
                    self._drop_queue(session)
                    break
                if not admitted:
                    if not session.aborting:
                        reason = "aborted"
                    break
                if not session.queue or session.aborting or session.closing is not None:
                    break
                texts, session.queue = _in_order(session.queue), []
                sent = _numbers_of(texts)
                if sent:
                    # Out of the queue, they are the agent's: it says that it has them only as it answers (``_say_taken``).
                    self._emit(session, protocol.HandedEvent(session_id=session.id, inputs=sent))
                from_host = any(isinstance(text, _Given) for text in texts)
                if from_host and session.owed:
                    # What came late and set nothing going goes with it, ahead of what is said now.
                    texts, session.owed = [*session.owed, *texts], []
                late = [text for text in texts if isinstance(text, _Own) and text.what]
                session.taken = max([session.taken, *sent])
                session.unanswered = sent
                self._before_turn(session, texts)
                work = "\n\n".join(texts)
                first = not session.briefed
                if first:
                    work = self._first_message(session, work)
                try:
                    session.human_in_turn = any(isinstance(text, _Given) and text.human for text in texts)
                    # Each turn's reply is its own: an agent that does not number its messages
                    # would have this one's run on from the last one's.
                    session.last_message_id = ""
                    session.reply_open = False
                    if (session.turn or not session.spec.commission_id) and any(
                        isinstance(text, _Given) and text.opening for text in texts
                    ):
                        # Of the commission before. (Not so as the first thing said since the session was
                        # started for one: that may be opened again, and what is kept here is of it.)
                        self._keep_reported(session, None)
                    if session.reported is not None and session.reported_in == session.turn:
                        session.last_text = ""
                    session.ended_calls.clear()
                    session.turn += 1
                    session.in_turn = True
                    session.cut = session.turned_away = False
                    self._back_at_work(session)
                    try:
                        answer = await process.connection.request(
                            "session/prompt",
                            {"sessionId": session.agent_id, "prompt": self._prompt_blocks(session, work, texts)},
                        )
                    finally:
                        session.in_turn = False
                        self._rest(session)
                        self._tell_after_turn(session)
                        self._turn_settled(session)
                        session.prompt_calls.clear()
                        session.turns += 1
                except asyncio.CancelledError:
                    # Given up on as its session closes (``_do_close``): whether it got them is not known either.
                    session.owed = [*_to_send_again(late), *session.owed]
                    raise
                except AcpClosed:
                    # The process is gone: announced where it was noticed, or below (``gone``).
                    # What it was sent of late results it may not have got: sent again (twice does no harm).
                    session.owed = [*_to_send_again(late), *session.owed]
                    break
                except AcpError as exc:
                    if not (
                        session.cut and not session.aborting and session.closing is None and process.connection.alive
                    ):
                        # Nor is it known that it has those of a turn it answered so.
                        session.owed = [*_to_send_again(late), *session.owed]
                        reason, error = "error", self._why(session, exc)
                        # The turn went wrong and is over: what would go on from it of itself (a
                        # result that comes late) does not; whether it is tried again is the host's.
                        session.stopped_upto = session.turn
                        # Nor does what came in before it went wrong and waits. What the host sent is
                        # not said to be taken: it tells that again when it takes the commission up.
                        self._drop_queue(session)
                        code, params = await self._over_account(session, exc)
                        if session.owed or session.note_behind:
                            # What it is owed by now, and what it had done, for a session taken up later.
                            await self._note_turn(session)
                        break
                    # Stopped by the driver at a limit, and it answered the stop with
                    # an error, not ``cancelled``: as if it had said that.
                    answer = {"stopReason": "cancelled"}
                # The agent took them: said only now, and not when they were
                # sent. A process that went before it had them, or a request it
                # refused, leaves them untold, so that whoever sent them knows
                # they may have to be sent again.
                self._say_taken(session, sent)
                session.unanswered = []
                self._turn_answered(session, answer, sent)
                stop_reason = str(answer.get("stopReason") or "") if isinstance(answer, dict) else ""
                if stop_reason == "cancelled":
                    # Stopped, maybe before it began: some (Codex) answer that no differently, and never
                    # had what it was sent. Its late results are sent again (twice does no harm).
                    session.owed = [*_to_send_again(late), *session.owed]
                if first and (self._kind is None or stop_reason != "cancelled" or session.heard_in == session.turn):
                    # The agent took it, so it is in the session's record. Until
                    # then the next message carries it (again, at worst): told
                    # twice does no harm, never told loses the commission.
                    session.briefed = True
                    await self._note_turn(session)
                if late or session.owed or session.note_behind:
                    # What it is owed, or is not any more, and what it had done, for a session that is taken up in another process.
                    await self._note_turn(session)
                if session.gone:
                    # Its process went meanwhile: the end is told now (below), whatever the user is
                    # still being asked (at a limit, say); nothing more is sent.
                    break
                refused = (
                    self._kind is not None and stop_reason == "cancelled" and session.refused_in == session.turn
                    and not session.cut and not session.aborting
                )
                # Counted anew from what the host sends: somebody may just have said how to go on.
                session.refused_turns = (0 if from_host else session.refused_turns) + 1 if refused else 0
                if session.cut and not session.aborting:
                    # Stopped by the driver: it goes on with what is queued once the user answered.
                    if session.limit_asked is not None and not session.limit_asked.done():
                        await asyncio.shield(session.limit_asked)
                    session.cut = False
                    if session.queue and not session.aborting and session.closing is None:
                        continue
                    if session.spec.resume_only and not session.aborting and session.closing is None:
                        # Allowed more: over for now, and the user says how it goes on.
                        break
                    reason = "aborted"
                    break
                if session.aborting or stop_reason == "cancelled":
                    if refused and session.spec.resume_only:
                        # The user, who did not allow it, is there to say how it goes on; and may have by now.
                        if session.queue:
                            continue
                        reason = "completed"
                        break
                    if refused and not session.spec.resume_only:
                        # Nobody stopped it: it ended the turn itself because something was not allowed.
                        # Told so, it goes on without it or says what is left undone.
                        from config.prompts.prompts_nekopower_acp import ACP_NOT_ALLOWED_GO_ON

                        try:
                            goes_on = await self._may_go_on_without(session)
                        except _HostUnsure as exc:
                            reason, error = "error", str(exc)
                            session.stopped_upto = session.turn
                            self._drop_queue(session)
                            break
                        if goes_on:
                            self._queue_own(session, ACP_NOT_ALLOWED_GO_ON, origin=session.turn)
                            if session.queue:
                                continue
                    reason = "aborted"
                    break
                if not session.queue:
                    # Told that what it called goes on and comes later: the turn it comes in is still to be.
                    await self._await_late(session)
        finally:
            try:
                await self._run_finishing(session)
            finally:
                session.runs += 1
                session.run = None
        if session.closing is not None or self._sessions.get(session.id) is not session:
            # Its close tells of the end, or whoever noticed that its process went (``_on_process_gone``).
            return
        if session.aborting and reason == "completed":
            # Stopped between two turns, or before the first one was sent.
            reason = "aborted"
        if reason != "completed" or session.aborting:
            # Stopped, whatever the agent answered the stop with (an error
            # leaves the reason at that), or gone wrong. What was queued by
            # then goes with it, and what came as its end was being seen to:
            # the host closes the session, and tells again what it is not
            # said to have taken.
            self._drop_queue(session)
        said = self._last_words(session) if reason == "completed" else {}
        session.aborting = False
        self._emit(
            session,
            protocol.EndedEvent(
                session_id=session.id,
                reason=reason,
                stop_reason=stop_reason or None,
                **said,
                error=error,
                code=code if reason == "error" else None,
                params=params if reason == "error" else {},
                inputs=session.taken,
                given=session.given,
                # (Counted on as the run ended, above.)
                run=session.runs - 1,
                open_inputs=list(session.unanswered),
                worked_on=self._worked_on(session),
            ),
        )
        if session.queue:
            # Arrived while the end was being announced: an idle session is started by it.
            session.run = asyncio.ensure_future(self._run(session))

    async def prompt(
        self,
        session_id: str,
        text: str,
        *,
        opening: bool = False,
        human: bool = True,
        serial: int | None = None,
        images: Sequence[Any] | None = (),
    ) -> None:
        session = await self._session(session_id, "prompt", serial)
        if session is None:
            return
        if self._shutdowns:
            self._reject(session_id, "prompt", "the runtime is shutting down", serial)
        elif session.run is not None:
            self._reject(session_id, "prompt", "a run is in progress", serial)
        else:
            self._queue(session, text, human=human, opening=opening, images=images, serial=serial)

    async def steer(self, session_id: str, text: str, *, human: bool = True, serial: int | None = None) -> None:
        await self._add(session_id, "steer", text, serial, human)

    async def follow_up(self, session_id: str, text: str, *, human: bool = True, serial: int | None = None) -> None:
        await self._add(session_id, "follow_up", text, serial, human)

    async def _add(self, session_id: str, command: str, text: str, serial: int | None, human: bool) -> None:
        session = await self._session(session_id, command, serial)
        if session is None:
            return
        if self._shutdowns:
            self._reject(session_id, command, "the runtime is shutting down", serial)
            return
        self._queue(session, text, human=human, serial=serial)

    async def withdraw(self, session_id: str, serial: int) -> None:
        session = await self._session(session_id, "withdraw", serial)
        if session is None:
            return
        # Only what waits behind a turn: with none under way, what is queued is what the next one is begun for.
        waits = session.queue if session.in_turn else ()
        found = next((text for text in waits if isinstance(text, _Given) and text.serial == serial), None)
        if found is not None:
            # (By which it is, and not by what it says: the same may have been said twice.)
            session.queue = [text for text in session.queue if text is not found]
        self._emit(session, protocol.WithdrawnEvent(session_id=session.id, serial=serial, done=found is not None))

    async def abort(
        self, session_id: str, *, keep_queue: bool = False, spare_background_jobs: bool = False
    ) -> None:
        # ``session/cancel`` stops the turn whole: there is no part of it to spare.
        del keep_queue, spare_background_jobs
        session = await self._session(session_id, "abort")
        if session is None:
            return
        self._drop_queue(session)
        # Whatever would go on from this turn of itself does not (``_queue_own``).
        session.stopped_upto = session.turn
        if session.run is None or session.process is None:
            return
        session.aborting = True
        self._wake(session)
        for task in list(session.asks):
            task.cancel()
        session.process.connection.notify("session/cancel", {"sessionId": session.agent_id})

    async def redirect(
        self,
        session_id: str,
        text: str,
        *,
        human: bool = True,
        serial: int | None = None,
        spare_background_jobs: bool = True,
    ) -> None:
        """Refuse: the agent takes one prompt at a time and cannot turn a run in another direction."""
        del text, human, spare_background_jobs
        self._reject(
            session_id, "redirect",
            f"a run in {self._name} cannot be redirected: {self._name} has no command for it", serial,
        )

    async def ask_ephemeral(self, session_id: str, ask_id: str, question: str) -> None:
        """Refuse: whatever the agent is asked becomes part of its session."""
        del question
        self._reject(session_id, "ask_ephemeral", f"{self._name} answers no question beside its session", ask_id=ask_id)

    async def cancel_ephemeral(self, session_id: str, ask_id: str) -> None:
        """Refuse: no side question was ever under way in the agent."""
        self._reject(session_id, "cancel_ephemeral", f"{self._name} answers no question beside its session", ask_id=ask_id)

    async def close(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is not None and not session.opening.done():
            await asyncio.shield(session.opening)
            session = self._sessions.get(session_id)
        if session is None:
            if session_id not in self._ending:
                self._reject(session_id, "close", f'unknown session "{session_id}"')
            # (Its process went: that end is on its way, and is the one of this close.)
            return
        # Not waited for, as in the built-in runtime: the host calls this
        # from the one task that takes in every session's events, and the
        # agent may take its time. The end is announced when it is closed.
        self._close_session(session)

    async def fork(
        self,
        session_id: str,
        *,
        session_dir: str,
        source_session_id: str,
        source_dir: str,
        upto: str | None = None,
        pending_tool_call_id: str | None = None,
    ) -> None:
        """Refuse: the agent keeps what was said in its sessions itself, and the host cannot copy one."""
        del session_dir, source_session_id, source_dir, upto, pending_tool_call_id
        self._reject(
            session_id, "fork", f"a session that runs in {self._name} cannot be copied: {self._name} has no command for it",
        )

    async def compact(
        self, session_id: str, *, sidecar: bool = False, expires_at: float | None = None
    ) -> None:
        """Refuse: the agent sums a conversation up by itself, when it sees fit, and takes no command for it."""
        del sidecar, expires_at
        self._reject(session_id, "compact", f"{self._name} sums a conversation up by itself and takes no command for it")

    def _close_session(self, session: AcpSession) -> asyncio.Future[None]:
        """Start closing a session, or join the close already under way."""
        if session.closing is None:
            session.closing = asyncio.get_running_loop().create_future()
            close_task = asyncio.ensure_future(self._do_close(session, session.closing))
            self._closing_tasks.add(close_task)
            close_task.add_done_callback(self._closing_tasks.discard)
        return session.closing

    async def _do_close(self, session: AcpSession, closed: asyncio.Future[None]) -> None:
        close_seconds = self._timeouts().close
        let_go = True
        until: float | None = None
        try:
            self._drop_queue(session, told=False)
            session.aborting = True
            self._wake(session)
            for task in list(session.asks):
                task.cancel()
            self._stop_asking(session)
            process = session.process
            if process is not None and process.connection.alive and session.agent_id:
                if self._can_close(process):
                    try:
                        # Closing stops the turn, its commands and its jobs.
                        await process.connection.request(
                            "session/close", {"sessionId": session.agent_id}, timeout=close_seconds
                        )
                    except (AcpError, asyncio.TimeoutError) as exc:
                        # The agent may still hold the session; see ``_forget``.
                        let_go = False
                        self._hold_process(process)
                        logger.warning("closing %s session %s failed: %s", self._name, session.id, exc)
                else:
                    # Without a command to close it, the agent keeps it.
                    process.holding += 1
                    if session.run is not None:
                        # Its turn is at least stopped.
                        process.connection.notify("session/cancel", {"sessionId": session.agent_id})
            run = session.run
            if run is not None:
                await asyncio.wait({run}, timeout=close_seconds)
                if not run.done():
                    run.cancel()
                    # What its turn was sent of late results is owed again as it ends, and noted below:
                    # one more limit for the two of them. (Not what is left of the first ones: an agent
                    # that does not answer uses those up, and nothing would be noted.)
                    until = asyncio.get_running_loop().time() + close_seconds
                    await asyncio.wait({run}, timeout=close_seconds)
        except Exception:  # noqa: BLE001 - a failing close still removes the session
            logger.exception("closing %s session %s failed", self._name, session.id)
        finally:
            try:
                counting = asyncio.get_running_loop().time()
                await self._all_counted(session)
                if until is not None:
                    # The time for noting is for that alone.
                    until += asyncio.get_running_loop().time() - counting
                await self._keep_owed(session, until=until)
            finally:
                self._forget(session, let_go=let_go)
                self._ending.pop(session.id, None)
                self._emit(session, protocol.EndedEvent(session_id=session.id, reason="closed"))
                closed.set_result(None)
                if session.process is not None:
                    self._end_if_done(session.process)

    def _end_if_done(self, process: AcpProcess) -> None:
        """End a process that has nothing left to do.

        One that held a single session (``OwnProcess``) and has none left; one
        that holds sessions it was not let go of (``unreleased``), which is
        given no new ones, once its last other session is gone; one that
        another took the place of, once it has none.
        """
        if process.sessions or process.retiring:
            return
        if not (
            isinstance(process.key, OwnProcess) or process.unreleased or self._processes.get(process.key) is not process
        ):
            return
        self._retire_apart(process)

    async def shutdown(self) -> None:
        """Close every session and end every process. Afterwards the runtime can be used again."""
        self._shutdowns += 1
        try:
            # Sessions on their way in are closed as soon as they exist. Those
            # that take too long are given up: none is to start, nor to start
            # a process, after this returned.
            starting = list(self._starting)
            if starting:
                await asyncio.wait([session.opening for session in starting], timeout=self._shutdown_opening_wait())
                late = [session for session in starting if not session.opening.done()]
                for session in late:
                    if session.opener is not None:
                        session.opener.cancel()
                if late:
                    await asyncio.wait([session.opening for session in late])
            async with self._process_lock:
                processes, self._processes = list(self._processes.values()), {}
            if processes:
                await asyncio.gather(*(self._retire(process) for process in processes), return_exceptions=True)
            # And those no longer listed: being ended for having been idle,
            # or told to let go of a session whose start failed.
            leaving = [*self._retiring, *self._closing_quietly]
            if leaving:
                await asyncio.gather(*leaving, return_exceptions=True)
            if self._ending:
                # Closed as its process went: in none any more, and what it is owed is still being noted.
                await asyncio.wait(list(self._ending.values()))
            for session in list(self._sessions.values()):
                # One whose process never came up, or was gone before it was closed.
                await asyncio.shield(self._close_session(session))
            if self._retiring:
                # Ended by those closes: one no longer listed that the last of them was in, say
                # (replaced for holding a session it was not let go of, ``unreleased``).
                await asyncio.gather(*list(self._retiring), return_exceptions=True)
            await self._endpoint.stop()
            await self._shutdown_done()
        finally:
            self._shutdowns -= 1
