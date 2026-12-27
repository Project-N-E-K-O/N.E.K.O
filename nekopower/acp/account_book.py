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

"""The accounts the user registered for each kind of agent, and the directory each has.

Design document ``07``. Below one directory of this computer's (never synced,
and not moved with the storage location: an agent keeps its sign-in in it)::

    accounts.json       what is known of each account: no secret
    keys.json           the keys the user filled in, in no answer and no log
    acc_1f2e3d4c/       what one account's program keeps, its sign-in among it

The sign-in the user already had on this computer is an account as well
(``OWN``), with no directory here: nothing of it is changed.

* **Signing in** is done by the user, in a terminal window that runs the
  agent's own command with the account's directory. The host waits for that
  window to be over, then asks the agent who is signed in (``standing.py``).
* **One person, one account**: the same sign-in in two directories refreshes
  each other's tokens away. A new account that turns out to be one there is
  already is refused, and its directory removed. One that was worked with is
  never removed that way.
* **Which one is used** is for the user to say. Where nothing is said it is
  the one used last; nothing here ever goes over to another by itself.

A single book has these files to itself. It keeps what it read, and writes a
whole file at every change.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from nekopower.acp import standing as standings
from nekopower.acp.accounts import (
    HOST, LOGIN_HOST, LOGIN_KEY, LOGIN_OWN, LOGIN_SUBSCRIPTION, OWN, AccountRefused, AccountWays, HostModelWay,
    environment_of, host_directory, host_environment, host_variables, key_of, variables_of, ways_of,
)
from nekopower.acp.catalog import KINDS, Found, Kind
from nekopower.acp.errors import AcpUnavailable
from nekopower.acp.standing import STATE_NEEDS_LOGIN, STATE_OK, STATE_UNKNOWN, Identity, Standing
from nekopower.outside import sharing
from nekopower.runtime_drivers import Stayed
from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

STATE_SIGNING_IN = "signing_in"
STATE_REFUSED = "refused"
_STATES = frozenset({STATE_OK, STATE_UNKNOWN, STATE_NEEDS_LOGIN, STATE_SIGNING_IN, STATE_REFUSED})

CODE_DUPLICATE = "account_duplicate"
CODE_OTHER_PERSON = "account_other_person"
# The user was to sign in to it again, and who did has not been seen since.
CODE_UNCONFIRMED = "account_unconfirmed"
# Nothing works with an account that has one of these, till the right one is seen to be signed in.
_HELD = frozenset({CODE_OTHER_PERSON, CODE_UNCONFIRMED})

NAME_MAX_CHARACTERS = 60
# How long a sign-in in a window is waited for, in seconds.
SIGN_IN_SECONDS = 900.0
# How long an agent may take to say who is signed in and what is left, in seconds.
ASK_SECONDS = 30.0
_WINDOW_POLL_SECONDS = 1.0
# What is left of a quota is written again after this long, though it is what it was.
_QUOTA_WRITE_SECONDS = 300.0

_FILE_VERSION = 1
_ACCOUNTS_FILE = "accounts.json"
_KEYS_FILE = "keys.json"
_REGISTERED_ID = re.compile(r"acc_[0-9a-f]{8}")
# What a directory is called from when its account is removed until it is gone.
_GONE = ".gone"
# And while its account is being removed: put back or given over to be removed, by what becomes of the record.
_LEAVING = ".leaving"
# Where what was put aside of its sessions goes then (``sharing.py``), beside the directories of the others. Nobody removes that.
STAYED = "before-sharing"


@dataclass(frozen=True, slots=True)
class Account:
    """One account of a kind, as the book has it. A key is not part of it."""

    id: str
    runtime: str
    login: str
    # What the user calls it; empty: the address it is signed in with.
    name: str = ""
    state: str = STATE_UNKNOWN
    code: str | None = None
    same_as: str | None = None
    identity: Identity | None = None
    quota: dict[str, Any] | None = None
    created_at: float | None = None
    last_used_at: float | None = None
    # When its sign-in was last begun.
    sign_in_at: float | None = None

    @property
    def shown_name(self) -> str:
        return self.name or (self.identity.email if self.identity is not None else None) or ""

    def _record(self) -> dict[str, Any]:
        """What is written down of it."""
        return {
            "id": self.id, "login": self.login, "name": self.name, "state": self.state, "code": self.code,
            "same_as": self.same_as, "identity": self.identity.to_json() if self.identity is not None else None,
            "quota": self.quota, "created_at": self.created_at, "last_used_at": self.last_used_at,
            "sign_in_at": self.sign_in_at,
        }

    @classmethod
    def _of_record(cls, runtime: str, value: Any) -> "Account | None":
        """Read what was written down; None for what is no account."""
        if not isinstance(value, Mapping) or not isinstance(value.get("id"), str):
            return None
        login = value.get("login")
        # The id names a directory that is removed with the account.
        if value["id"] == OWN:
            fits = login == LOGIN_OWN
        else:
            fits = login in (LOGIN_SUBSCRIPTION, LOGIN_KEY) and _REGISTERED_ID.fullmatch(value["id"]) is not None
        if not fits:
            return None

        def word(name: str) -> str | None:
            return value[name] if isinstance(value.get(name), str) else None

        def number(name: str) -> float | None:
            given = value.get(name)
            return float(given) if isinstance(given, (int, float)) and not isinstance(given, bool) else None

        state = value.get("state")
        return cls(
            id=value["id"], runtime=runtime, login=login, name=word("name") or "",
            state=state if isinstance(state, str) and state in _STATES else STATE_UNKNOWN,
            code=word("code"), same_as=word("same_as"), identity=Identity.from_json(value.get("identity")),
            quota=value["quota"] if isinstance(value.get("quota"), dict) else None,
            created_at=number("created_at"), last_used_at=number("last_used_at"), sign_in_at=number("sign_in_at"),
        )


@dataclass(frozen=True, slots=True)
class SignIn:
    """A sign-in as it was begun."""

    account: Account
    # Whether a window was opened for it. Where not, the user runs ``command`` in one of their own.
    window: bool
    command: str
    # What the user types into the program then, where the command alone does not sign in.
    then: str | None = None


@dataclass(frozen=True, slots=True)
class _Table:
    """All of ``accounts.json``. A change makes another."""

    # By runtime, in the order they were registered; ``OWN`` only once something is known of it.
    accounts: Mapping[str, tuple[Account, ...]]
    # The one that was used last, by runtime.
    last_used: Mapping[str, str]
    # What is on record there and no account to this version (a later one's, say): written again as it was read.
    unread: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)

    def of(self, runtime: str) -> tuple[Account, ...]:
        """Return the accounts of a kind, the user's own sign-in first."""
        registered = self.accounts.get(runtime, ())
        own = next((account for account in registered if account.id == OWN), None)
        return (
            own or Account(id=OWN, runtime=runtime, login=LOGIN_OWN),
            *(account for account in registered if account.id != OWN),
        )

    def default(self, runtime: str) -> str:
        used = self.last_used.get(runtime)
        return used if any(account.id == used for account in self.of(runtime)) else OWN

    def with_account(self, account: Account) -> "_Table":
        had = self.accounts.get(account.runtime, ())
        if any(item.id == account.id for item in had):
            now = tuple(account if item.id == account.id else item for item in had)
        else:
            now = (*had, account)
        return replace(self, accounts={**self.accounts, account.runtime: now})

    def without(self, runtime: str, ids: Sequence[str]) -> "_Table":
        left = tuple(account for account in self.accounts.get(runtime, ()) if account.id not in ids)
        used = {name: used for name, used in self.last_used.items() if name != runtime or used not in ids}
        return replace(self, accounts={**self.accounts, runtime: left}, last_used=used)

    def to_json(self) -> dict[str, Any]:
        listed = {
            name: [*(account._record() for account in self.accounts.get(name, ())), *self.unread.get(name, ())]
            for name in dict.fromkeys((*self.accounts, *self.unread))
        }
        return {
            "version": _FILE_VERSION,
            "accounts": {name: items for name, items in listed.items() if items},
            "last_used": dict(self.last_used),
        }


def _read_json(path: Path) -> dict[str, Any]:
    """Read one of the book's files; ``{}`` where there is none. Blocking.

    Raises ``AccountRefused`` (``accounts_unreadable``) for one that cannot
    be read: it is not taken for empty, as the next change would write over it.
    """
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("%s cannot be read (%s)", path.name, type(exc).__name__)
        raise AccountRefused("accounts_unreadable", file=path.name) from exc
    if not isinstance(value, dict) or value.get("version") != _FILE_VERSION:
        logger.warning("%s is not of a form that is known", path.name)
        raise AccountRefused("accounts_unreadable", file=path.name)
    return value


def _make_directory(root: Path, account: Account, ways: AccountWays) -> Path:
    """Make an account's directory with what it begins with; what is in it already stays as it is. Blocking."""
    directory = root / account.id
    # For the user alone, where the system has such a thing: a sign-in is kept in it.
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for below in ways.home.values():
        if below:
            (directory / below).mkdir(parents=True, exist_ok=True)
    for name, text in (ways.key_seeds if account.login == LOGIN_KEY else ways.seeds).items():
        with contextlib.suppress(FileExistsError), open(directory / name, "x", encoding="utf-8", newline="\n") as file:
            file.write(text)
    return directory


def _set_aside(directory: Path) -> Path | None:
    """Rename a directory that is to be removed; None where there is none. Raises ``OSError`` while a program is in it."""
    gone = directory.with_name(f"{directory.name}-{secrets.token_hex(3)}{_GONE}")
    try:
        os.rename(directory, gone)
    except FileNotFoundError:
        return None
    return gone


def _settle_leaving(root: Path, registered: Collection[str]) -> None:
    """See to the directories of accounts whose removal was cut short: put back where they are registered still. Blocking."""
    for leaving in root.glob(f"*{_LEAVING}"):
        directory = leaving.with_name(leaving.name.removesuffix(_LEAVING))
        try:
            if directory.name in registered:
                os.rename(leaving, directory)
            else:
                _set_aside(leaving)
        except OSError as exc:
            logger.warning("an account's directory was left half removed (%s)", type(exc).__name__)


def _carry_off(directory: Path) -> Stayed:
    """Move what was put aside of an account's sessions out of its directory, which must stay where not all of it went. Blocking.

    Where it cannot even be looked for, there may be some.
    """
    account = _REGISTERED_ID.match(directory.name)
    place = directory.parent / STAYED / (account.group() if account else directory.name)
    try:
        moved, left = sharing.carry_off(directory, place)
    except OSError as exc:
        logger.warning("what was put aside of a removed account's sessions could not be looked for yet (%s)", type(exc).__name__)
        return Stayed((str(place),), later=True)
    if moved:
        logger.info("what was put aside of a removed account's sessions stays: %s", ", ".join(map(str, moved)))
    return Stayed((str(place),), later=True) if left else Stayed(tuple(map(str, moved)))


def _remove_set_aside(root: Path) -> None:
    """Remove every directory that was set aside; what of it cannot be is tried again next time. Blocking.

    What a link in it leads to stays: ``rmtree`` removes a link, a junction as well, and does not follow it.
    So does what was put aside of its sessions, or nothing of it is removed.
    One file that cannot be removed keeps none of the others: the user's sign-in is among them.
    """
    left: list[str] = []

    def clear_read_only(function: Callable[[str], Any], path: str, _info: Any) -> None:
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            function(path)
        except FileNotFoundError:
            # Gone already, which is what was wanted.
            pass
        except OSError as exc:
            left.append(type(exc).__name__)

    try:
        found = [entry.path for entry in os.scandir(root) if entry.name.endswith(_GONE)]
    except OSError:
        return
    for path in found:
        left.clear()
        try:
            if _carry_off(Path(path)).later:
                continue
            shutil.rmtree(sharing.fs_path(path), onerror=clear_read_only)
        except OSError as exc:
            left.append(type(exc).__name__)
        if left:
            logger.warning("%d of what a removed account left cannot be removed yet (%s)", len(left), ", ".join(sorted(set(left))))


def _user_environment() -> dict[str, str]:
    """Return the host's environment as an agent gets it: without the host's own secrets."""
    from nekopower.runtime.tools.procs import env_for_task_agent_subprocess

    return env_for_task_agent_subprocess(os.environ)


def open_window(argv: Sequence[str], cwd: str, env: Mapping[str, str]) -> "subprocess.Popen[bytes] | None":
    """Run a program in a terminal window of its own; None where that is not done on this system, or fails. Blocking."""
    if sys.platform != "win32":
        return None
    try:
        return subprocess.Popen(list(argv), cwd=cwd, env=dict(env), creationflags=subprocess.CREATE_NEW_CONSOLE)
    except OSError as exc:
        logger.warning("no window could be opened to sign in (%s)", type(exc).__name__)
        return None


def command_line(
    argv: Sequence[str], variables: Mapping[str, str], *, without: Sequence[str] = (), windows: bool = sys.platform == "win32",
) -> str:
    """Return what the user pastes into a terminal to run a program with some variables set and others not (PowerShell on Windows)."""
    without = [name for name in without if name not in variables]
    if not windows:
        cleared = " ".join(("env", *(f"-u {name}" for name in without))) if without else ""
        given = (f"{name}={shlex.quote(value)}" for name, value in variables.items())
        return " ".join((*([cleared] if cleared else []), *given, shlex.join(argv)))

    def quoted(text: str) -> str:
        return "'" + text.replace("'", "''") + "'"

    return "; ".join((
        *([f"Remove-Item {', '.join(f'Env:{name}' for name in without)} -ErrorAction SilentlyContinue"] if without else []),
        *(f"$env:{name} = {quoted(value)}" for name, value in variables.items()),
        "& " + " ".join(quoted(part) for part in argv),
    ))


async def _nobody(runtime: str, account_id: str) -> list[dict[str, Any]]:
    del runtime, account_id
    return []


async def _nothing_to_end(runtime: str, account_id: str) -> bool:
    del runtime, account_id
    return True


class AccountBook:
    """The accounts of every kind, and all that is done with them.

    ``find`` returns a kind's program as the user installed it (blocking, and
    ``AcpUnavailable`` where it is not there). ``working`` names the sessions
    at work with an account just now, and ``let_go`` ends the processes that
    are up for it and do nothing: both are asked before its directory or its
    sign-in is touched.
    """

    def __init__(
        self,
        root: Path | Callable[[], Path],
        *,
        find: Callable[[str], Found],
        working: Callable[[str, str], Awaitable[list[dict[str, Any]]]] = _nobody,
        let_go: Callable[[str, str], Awaitable[bool]] = _nothing_to_end,
        kinds: Mapping[str, Kind] | None = None,
        ways: Callable[[str], AccountWays | None] = ways_of,
        environment: Callable[[], Mapping[str, str]] = _user_environment,
        ask: Callable[..., Awaitable[Standing]] = standings.ask,
        window: Callable[[Sequence[str], str, Mapping[str, str]], Any] = open_window,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._root_source = root
        self._find = find
        self._working = working
        self._let_go = let_go
        self._kinds = KINDS if kinds is None else kinds
        self._ways_of = ways
        self._environment = environment
        self._ask = ask
        self._window = window
        self._clock = clock
        self._table: _Table | None = None
        # Held for a change of either file, and while either is read for the first time.
        self._lock = asyncio.Lock()
        # Accounts whose sign-in is waited for, with the task that waits.
        self._waiting: dict[tuple[str, str], asyncio.Task[None]] = {}
        # Accounts being asked about: whoever asks meanwhile gets the same answer.
        self._asking: dict[tuple[str, str], asyncio.Task[Account]] = {}
        # By account: held while it is changed, from the look at whether anything is at work with it on.
        # Whatever is to be started with it waits, and goes by what it is then.
        self._changing: dict[tuple[str, str], asyncio.Lock] = {}

    def bind(
        self, *, working: Callable[[str, str], Awaitable[list[dict[str, Any]]]],
        let_go: Callable[[str, str], Awaitable[bool]],
    ) -> None:
        """Say who knows the sessions at work with an account, and who ends its processes: whoever runs them."""
        self._working = working
        self._let_go = let_go

    # -- the files ---------------------------------------------------------

    def _root(self) -> Path:
        source = self._root_source
        return Path(source() if callable(source) else source)

    def _read_table(self) -> _Table:
        root = self._root()
        raw = _read_json(root / _ACCOUNTS_FILE)
        listed = raw.get("accounts")
        accounts: dict[str, tuple[Account, ...]] = {}
        unread: dict[str, tuple[Any, ...]] = {}
        for runtime, items in listed.items() if isinstance(listed, dict) else ():
            read = {}
            for item in items if isinstance(items, list) else ():
                account = Account._of_record(runtime, item)
                if account is not None:
                    read.setdefault(account.id, account)
                else:
                    unread[runtime] = (*unread.get(runtime, ()), item)
            accounts[runtime] = tuple(read.values())
        # What an earlier run did not get to the end of, or could not remove.
        if isinstance(listed, dict):
            # (Where there is no record at all, nothing says of what is there that its account is gone.)
            registered = {account.id for items in accounts.values() for account in items}
            registered.update(str(item.get("id")) for items in unread.values() for item in items if isinstance(item, dict))
            _settle_leaving(root, registered)
            self._drop_keys_but(registered)
        _remove_set_aside(root)
        used = raw.get("last_used")
        return _Table(accounts=accounts, unread=unread, last_used={
            runtime: name for runtime, name in (used.items() if isinstance(used, dict) else ()) if isinstance(name, str)
        })

    def _write(self, name: str, value: Mapping[str, Any]) -> None:
        from utils.file_utils import atomic_write_json

        root = self._root()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write_json(root / name, value)

    async def _loaded(self) -> _Table:
        """Return the table; the lock is held."""
        if self._table is None:
            # Seen through: it clears up, which is over before the next one gets the lock.
            self._table = await to_thread_through_cancellation(self._read_table)
        return self._table

    async def _read(self) -> _Table:
        if self._table is not None:
            return self._table
        async with self._lock:
            return await self._loaded()

    async def _change(self, change: Callable[[_Table], _Table]) -> _Table:
        """Change the table and write it down; what ``change`` raises leaves it as it was."""
        async with self._lock:
            had = await self._loaded()
            now = change(had)

            def put() -> None:
                self._write(_ACCOUNTS_FILE, now.to_json())
                # With the file, also where whoever asked for it is gone by then.
                self._table = now

            if now != had:
                await to_thread_through_cancellation(put)
            return now

    def _read_keys(self) -> dict[str, dict[str, str]]:
        keys = _read_json(self._root() / _KEYS_FILE).get("keys")
        return {
            name: {field: text for field, text in given.items() if isinstance(text, str)}
            for name, given in (keys.items() if isinstance(keys, dict) else ()) if isinstance(given, dict)
        }

    def _drop_keys_but(self, registered: Collection[str]) -> None:
        """Take away the keys of accounts there are none of any more. Blocking."""
        with contextlib.suppress(AccountRefused, OSError):
            keys = self._read_keys()
            kept = {name: given for name, given in keys.items() if name in registered}
            if kept != keys:
                self._write(_KEYS_FILE, {"version": _FILE_VERSION, "keys": kept})

    async def _put_key(self, account_id: str, given: Mapping[str, str] | None) -> None:
        """Write down an account's key, or take it away (``None``)."""
        def put() -> None:
            keys = self._read_keys()
            if given is None and account_id not in keys:
                return
            keys.pop(account_id, None)
            if given is not None:
                keys[account_id] = dict(given)
            self._write(_KEYS_FILE, {"version": _FILE_VERSION, "keys": keys})

        async with self._lock:
            await to_thread_through_cancellation(put)

    # -- what there is -----------------------------------------------------

    def _ways(self, runtime: str) -> AccountWays:
        ways = self._ways_of(runtime) if runtime in self._kinds else None
        if ways is None:
            raise AccountRefused("accounts_none")
        return ways

    def host_way(self, runtime: str) -> HostModelWay | None:
        """Return how a kind uses the model the user set up with the host; None where it cannot."""
        ways = self._ways_of(runtime) if runtime in self._kinds else None
        return ways.host_model if ways is not None else None

    def has_accounts(self, runtime: str) -> bool:
        """Whether a runtime is one that is given accounts at all."""
        return runtime in self._kinds and self._ways_of(runtime) is not None

    def _as_it_is_now(self, account: Account) -> Account:
        """Return an account whose sign-in nobody waits for any more as one that is not signed in."""
        if account.state != STATE_SIGNING_IN or (account.runtime, account.id) in self._waiting:
            return account
        begun = account.sign_in_at
        if begun is not None and 0 <= self._clock() - begun < SIGN_IN_SECONDS:
            return account
        return replace(account, state=STATE_NEEDS_LOGIN)

    async def accounts(self, runtime: str) -> list[Account]:
        """Return a kind's accounts as they were last known: the user's own sign-in, then in the order they were registered."""
        self._ways(runtime)
        return [self._as_it_is_now(account) for account in (await self._read()).of(runtime)]

    async def account(self, runtime: str, account_id: str) -> Account:
        """Return one account; raises ``AccountRefused`` (``no_account``) where the kind has none of that id.

        The one that uses the host's model (``HOST``) is there for every kind
        that can. It is in no list of the book's: nothing of it is the
        user's to change, and whether it can be used just now depends on that
        model, which the host knows (``FamiliarAccounts``).
        """
        if account_id == HOST and self._ways(runtime).host_model is not None:
            return Account(id=HOST, runtime=runtime, login=LOGIN_HOST, state=STATE_OK)
        found = next((account for account in await self.accounts(runtime) if account.id == account_id), None)
        if found is None:
            raise AccountRefused("no_account")
        return found

    async def default(self, runtime: str) -> str:
        """Return the account that is used where none is named: the one used last."""
        ways, table = self._ways(runtime), await self._read()
        if ways.host_model is not None and table.last_used.get(runtime) == HOST:
            return HOST
        return table.default(runtime)

    async def summary(self, runtime: str) -> dict[str, Any] | None:
        """Return what a page is told of a kind's accounts beside its name; None for one that has none."""
        if not self.has_accounts(runtime):
            return None
        accounts = await self.accounts(runtime)
        return {
            **self._ways(runtime).to_json(),
            "count": len(accounts), "default": await self.default(runtime), "signed_in": self._signed_in(accounts),
        }

    @staticmethod
    def _signed_in(accounts: Sequence[Account]) -> str:
        """Whether there is an account to work with: ``yes``, ``no``, or ``unknown`` while one was not asked about."""
        there = [account for account in accounts if account.state != STATE_REFUSED]
        # One with a key has it there; whether the key is taken was not tried.
        if any(
            account.state == STATE_OK or (account.login == LOGIN_KEY and account.state != STATE_NEEDS_LOGIN)
            for account in there
        ):
            return "yes"
        return "no" if all(account.state == STATE_NEEDS_LOGIN for account in there) else "unknown"

    async def own_sign_in(self, runtime: str) -> dict[str, Any] | None:
        """Return how the user signs in to the program they installed, in a terminal of their own (``own``).

        None where it is not installed, or has no sign-in.
        """
        ways = self._ways_of(runtime) if self.has_accounts(runtime) else None
        if ways is None or not (ways.sign_in or ways.sign_in_then):
            return None
        try:
            program = await asyncio.to_thread(self._find, runtime)
        except AcpUnavailable:
            return None
        return {"command": command_line((*program.command, *ways.sign_in), program.env), "then": ways.sign_in_then}

    def to_json(self, account: Account, used_by: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
        """Return an account as a page gets it."""
        # (Neither the sign-in the user had before nor the host's model is the user's to change here.)
        registered = account.login not in (LOGIN_OWN, LOGIN_HOST)
        settled = account.state != STATE_REFUSED
        free = (account.runtime, account.id) not in self._waiting
        return {
            "id": account.id, "runtime": account.runtime, "name": account.shown_name, "login": account.login,
            "state": account.state, "code": account.code, "same_as": account.same_as,
            "identity": account.identity.to_json() if account.identity is not None else None,
            "quota": account.quota, "used_by": [dict(item) for item in used_by],
            "last_used_at": account.last_used_at, "created_at": account.created_at,
            "can": {
                "rename": registered and settled,
                "sign_in": registered and settled and free,
                "delete": registered and free,
                # An agent given a key says nothing of it before it works with it.
                "check": settled and free and account.login not in (LOGIN_KEY, LOGIN_HOST),
            },
        }

    # -- registering -------------------------------------------------------

    async def _program(self, runtime: str) -> Found:
        try:
            return await asyncio.to_thread(self._find, runtime)
        except AcpUnavailable as exc:
            raise AccountRefused("runtime_not_installed", reason=str(exc)) from exc

    @staticmethod
    def _name(name: Any) -> str:
        if not isinstance(name, str) or len(name := " ".join(name.split())) > NAME_MAX_CHARACTERS:
            raise AccountRefused("bad_text", field="name")
        return name

    def _new(self, table: _Table, runtime: str, login: str, name: str) -> Account:
        # Not only this kind's: the directories of all are side by side.
        taken = {account.id for items in table.accounts.values() for account in items}
        while (account_id := f"acc_{secrets.token_hex(4)}") in taken:
            pass
        return Account(id=account_id, runtime=runtime, login=login, name=name, created_at=self._clock())

    async def add_subscription(self, runtime: str, *, name: str = "", understood: bool = False) -> SignIn:
        """Register an account the user is to sign in to, and open the window for it.

        Raises ``AccountRefused``: ``account_subscription_unsupported``,
        ``runtime_not_installed``, or ``account_confirm`` where the kind has a
        sign-in already and the user was not told what that means (``understood``).
        """
        ways = self._ways(runtime)
        if ways.subscription != "many" or not (ways.sign_in or ways.sign_in_then):
            raise AccountRefused("account_subscription_unsupported")
        name = self._name(name)
        program = await self._program(runtime)
        over = [
            account.id for account in await self.accounts(runtime)
            if account.state == STATE_REFUSED and await self._removed_directory(account.id)
        ]
        made: list[Account] = []

        def add(table: _Table) -> _Table:
            table = table.without(runtime, over)
            # The user's own counts unless it is known that nobody is signed in there.
            if not understood and any(
                account.login == LOGIN_SUBSCRIPTION or (account.id == OWN and account.state != STATE_NEEDS_LOGIN)
                for account in table.of(runtime)
            ):
                raise AccountRefused("account_confirm")
            account = replace(
                self._new(table, runtime, LOGIN_SUBSCRIPTION, name), state=STATE_SIGNING_IN, sign_in_at=self._clock(),
            )
            made.append(account)
            return table.with_account(account)

        await self._change(add)
        return await self._begin_sign_in(made[0], ways, program)

    async def add_key(self, runtime: str, given: Mapping[str, Any], *, name: str = "") -> Account:
        """Register an account with a key. The key is not tried: that would use some of what is paid for."""
        ways = self._ways(runtime)
        key = key_of(ways, given)
        name = self._name(name)
        account = self._new(await self._read(), runtime, LOGIN_KEY, name)
        try:
            # First the key: an account without one would be there to choose and could not work.
            await self._put_key(account.id, key)
            await self._change(lambda table: table.with_account(account))
        except BaseException:
            if all(kept.id != account.id for kept in (await self._read()).of(runtime)):
                await self._put_key(account.id, None)
            raise
        return account

    # -- signing in --------------------------------------------------------

    async def _begin_sign_in(self, account: Account, ways: AccountWays, program: Found) -> SignIn:
        with contextlib.suppress(AccountRefused):
            # Looked for once more: the one found before may have been replaced and removed since. From here
            # on, as it is on record that somebody signs in, none is removed (``AcpKindDriver._tidy``).
            program = await self._program(account.runtime)
        directory = await asyncio.to_thread(_make_directory, self._root(), account, ways)
        argv = (*program.command, *ways.sign_in)
        environment = {**environment_of(ways, self._environment(), directory), **program.env}
        opened = await asyncio.to_thread(self._window, argv, str(directory), environment)
        if opened is not None:
            place = (account.runtime, account.id)
            waiting = asyncio.create_task(self._wait_for_sign_in(account, opened), name=f"sign-in-{account.id}")
            self._waiting[place] = waiting
        return SignIn(
            account=account, window=opened is not None,
            # As the window has it: nothing the user has set in their terminal takes the place of the account.
            command=command_line(argv, {**variables_of(ways, directory), **program.env}, without=ways.overrides),
            then=ways.sign_in_then,
        )

    async def _wait_for_sign_in(self, account: Account, window: Any) -> None:
        """Wait until the window of a sign-in is over, and ask who is signed in."""
        place = (account.runtime, account.id)
        try:
            until = (account.sign_in_at or self._clock()) + SIGN_IN_SECONDS
            while window.poll() is None and self._clock() < until:
                await asyncio.sleep(_WINDOW_POLL_SECONDS)
            await asyncio.shield(self._ask_now(account.runtime, account.id))
        except AccountRefused as exc:
            logger.info("who signed in to an account could not be asked (%s)", exc.code)
        except Exception:  # noqa: BLE001 - nobody waits for this task; the account says it is not signed in
            logger.exception("what became of a sign-in could not be written down")
        finally:
            if self._waiting.get(place) is asyncio.current_task():
                del self._waiting[place]

    async def sign_in(self, runtime: str, account_id: str) -> SignIn:
        """Open the window for signing in to an account again; the same person is to sign in as before."""
        ways = self._ways(runtime)
        async with self._change_of(runtime, account_id):
            account = await self._free(runtime, account_id)
            if account.state == STATE_REFUSED:
                raise AccountRefused("no_account")
            if account.login != LOGIN_SUBSCRIPTION:
                raise AccountRefused("account_subscription_unsupported")
            program = await self._program(runtime)
            await self._end_processes(runtime, account_id)
            begun = await self._update(runtime, account_id, lambda now: replace(
                now, state=STATE_SIGNING_IN, sign_in_at=self._clock(),
                code=now.code or (CODE_UNCONFIRMED if now.identity is not None and now.identity.tells_who else None),
            ))
            return await self._begin_sign_in(begun, ways, program)

    async def change_key(self, runtime: str, account_id: str, given: Mapping[str, Any]) -> Account:
        """Change what was filled in for an account with a key; a field that is not given stays."""
        ways = self._ways(runtime)
        async with self._change_of(runtime, account_id):
            account = await self._free(runtime, account_id)
            if account.login != LOGIN_KEY:
                raise AccountRefused("account_key_unsupported")
            async with self._lock:
                had = (await asyncio.to_thread(self._read_keys)).get(account_id)
            key = key_of(ways, given, had=had)
            await self._end_processes(runtime, account_id)
            await self._put_key(account_id, key)
            return await self._update(runtime, account_id, lambda now: replace(now, state=STATE_UNKNOWN, code=None))

    def _change_of(self, runtime: str, account_id: str) -> asyncio.Lock:
        return self._changing.setdefault((runtime, account_id), asyncio.Lock())

    @contextlib.asynccontextmanager
    async def held(self, runtime: str, account_id: str) -> AsyncIterator[None]:
        """Hold an account while something is done with what its directory has: nothing is up with it, and whatever is to be started waits (``environment``).

        Raises ``AccountRefused``: ``account_in_use`` where something is at
        work with it, ``account_busy`` while somebody signs in as it, or who
        is signed in is being asked.
        """
        async with self._change_of(runtime, account_id):
            if (runtime, account_id) in self._waiting or (runtime, account_id) in self._asking:
                raise AccountRefused("account_busy")
            if (await self.account(runtime, account_id)).state == STATE_SIGNING_IN:
                # In a terminal of their own: there was no window for it here.
                raise AccountRefused("account_busy")
            await self._end_processes(runtime, account_id)
            yield

    async def _end_processes(self, runtime: str, account_id: str) -> None:
        """End the processes that are up for an account; raises ``AccountRefused`` where something came to be at work in one."""
        if not await self._let_go(runtime, account_id):
            raise AccountRefused("account_in_use", used_by=await self._working(runtime, account_id))

    async def _free(self, runtime: str, account_id: str) -> Account:
        """Return a registered account nothing is done with just now; raises ``AccountRefused`` for any other."""
        account = await self.account(runtime, account_id)
        if account.login in (LOGIN_OWN, LOGIN_HOST):
            raise AccountRefused("account_own")
        place = (runtime, account_id)
        if place in self._waiting or place in self._asking:
            raise AccountRefused("account_busy")
        working = await self._working(runtime, account_id)
        if working:
            raise AccountRefused("account_in_use", used_by=working)
        return account

    async def _update(self, runtime: str, account_id: str, change: Callable[[Account], Account]) -> Account:
        """Change one account as it is now; raises ``AccountRefused`` (``no_account``) where it is gone."""
        def update(table: _Table) -> _Table:
            now = next((account for account in table.of(runtime) if account.id == account_id), None)
            if now is None:
                raise AccountRefused("no_account")
            changed = change(now)
            return table if changed == now else table.with_account(changed)

        table = await self._change(update)
        return self._as_it_is_now(next(account for account in table.of(runtime) if account.id == account_id))

    # -- asking who is signed in and what is left ---------------------------

    async def check(self, runtime: str, account_id: str) -> Account:
        """Ask an account's agent who is signed in and what is left; no model is asked, and nothing is used up."""
        # Not begun while the account is being changed: who was signed in before says nothing of who is after.
        # (Begun before that, it is in the way of the change: ``_free``.)
        async with self._change_of(runtime, account_id):
            account = await self.account(runtime, account_id)
            if account.login in (LOGIN_KEY, LOGIN_HOST) or account.state == STATE_REFUSED:
                return account
            if (runtime, account_id) in self._waiting:
                raise AccountRefused("account_busy")
            asking = self._ask_now(runtime, account_id)
        return await asyncio.shield(asking)

    def _ask_now(self, runtime: str, account_id: str) -> "asyncio.Task[Account]":
        """Ask, or return the one that asks already. It goes on when nobody waits for it any more."""
        place = (runtime, account_id)
        asking = self._asking.get(place)
        if asking is None:
            asking = asyncio.create_task(self._ask_and_settle(runtime, account_id), name=f"ask-{account_id}")
            self._asking[place] = asking

            def over(task: "asyncio.Task[Account]") -> None:
                if self._asking.get(place) is task:
                    del self._asking[place]
                # Seen, though whoever asked may have gone.
                if not task.cancelled():
                    task.exception()

            asking.add_done_callback(over)
        return asking

    async def _standing(self, account: Account, program: Found) -> Standing:
        kind, ways = self._kinds[account.runtime], self._ways(account.runtime)
        environment = await self._environment_for(account)
        return await self._ask(
            (*program.command, *kind.args, *kind.cautious.args), cwd=os.path.expanduser("~"),
            env={**environment, **program.env, **kind.cautious.env},
            quota=ways.quota == "before_session", now=self._clock(), timeout=ASK_SECONDS,
        )

    async def _ask_and_settle(self, runtime: str, account_id: str) -> Account:
        account = await self.account(runtime, account_id)
        program = await self._program(runtime)
        said = await self._standing(account, program)
        if self._is_new(account) and said.identity is not None and said.identity.email:
            await self._know_own(runtime, program)
        refused = False

        def settle(table: _Table) -> _Table:
            nonlocal refused
            now = next((item for item in table.of(runtime) if item.id == account_id), None)
            if now is None:
                raise AccountRefused("no_account")
            settled = self._settled(now, said, [
                item for item in table.of(runtime)
                # (Whoever was signed in before the user signed out of their own is not there any more.)
                if item.id != account_id and not (item.id == OWN and item.state == STATE_NEEDS_LOGIN)
            ])
            refused = settled.state == STATE_REFUSED
            return table.with_account(settled)

        table = await self._change(settle)
        if refused:
            # Where it cannot be yet, it is tried again as the account is removed.
            await self._removed_directory(account_id)
        return self._as_it_is_now(next(item for item in table.of(runtime) if item.id == account_id))

    async def _know_own(self, runtime: str, program: Found) -> None:
        """Ask who the user's own sign-in is, as a new account may be the same: they change it without the host being told."""
        said = await self._standing(await self.account(runtime, OWN), program)
        await self._update(runtime, OWN, lambda now: self._settled(now, said, ()))

    @staticmethod
    def _is_new(account: Account) -> bool:
        """Whether nobody worked with a registered account yet, and nobody was seen signed in to it."""
        return account.login == LOGIN_SUBSCRIPTION and account.identity is None and account.last_used_at is None

    def _settled(self, account: Account, said: Standing, others: Sequence[Account]) -> Account:
        """Return an account with what its agent said of it."""
        who, known = said.identity, account.identity
        if account.code in _HELD and (who is None or known is None or not who.is_again(known)):
            # Till the right one is seen to be back, also where nobody is signed in: who does next is not known.
            other = who is not None and who.is_other_than(known)
            return replace(account, state=STATE_NEEDS_LOGIN, code=CODE_OTHER_PERSON if other else account.code)
        if said.state == STATE_NEEDS_LOGIN:
            return replace(account, state=STATE_NEEDS_LOGIN, code=None)
        if said.state == STATE_UNKNOWN:
            return replace(account, state=STATE_UNKNOWN)
        if account.login == LOGIN_SUBSCRIPTION and who is not None:
            if who.is_other_than(account.identity):
                # What was talked about with the account is in its directory: another person is another account.
                return replace(account, state=STATE_NEEDS_LOGIN, code=CODE_OTHER_PERSON)
            same = next((other for other in others if who.is_same_as(other.identity)), None)
            if same is not None and self._is_new(account):
                return replace(
                    account, state=STATE_REFUSED, code=CODE_DUPLICATE, same_as=same.id, identity=who, quota=None,
                )
        # The user may sign in as someone else on their own: what is left of the one before says nothing then.
        stale = who is not None and who.is_other_than(account.identity)
        return replace(
            account, state=STATE_OK, code=None, same_as=None, identity=who or account.identity,
            quota=said.quota or (None if stale else account.quota),
        )

    # -- changing and removing -----------------------------------------------

    async def rename(self, runtime: str, account_id: str, name: str) -> Account:
        """Give an account another name; an empty one leaves it with the address it is signed in with."""
        self._ways(runtime)
        if account_id == OWN:
            raise AccountRefused("account_own")
        name = self._name(name)
        return await self._update(runtime, account_id, lambda now: replace(now, name=name))

    async def _remove_directory(self, account_id: str) -> None:
        """Remove an account's directory; raises ``OSError`` while a program is in it."""
        root = self._root()
        if await to_thread_through_cancellation(_set_aside, root / account_id) is not None:
            await asyncio.to_thread(_remove_set_aside, root)

    async def _removed_directory(self, account_id: str) -> bool:
        """Remove an account's directory; False while it cannot be."""
        try:
            await self._remove_directory(account_id)
        except OSError as exc:
            # Windows does not let go of a directory a program has files open in.
            logger.info("an account's directory is still in use (%s)", type(exc).__name__)
            return False
        return True

    async def remove(self, runtime: str, account_id: str) -> Stayed:
        """Remove an account, its directory and its key. Nobody is signed out with its maker.

        What was put aside as its sessions came to be shared is not removed
        with it: returns where that is.
        """
        self._ways(runtime)
        async with self._change_of(runtime, account_id):
            await self._free(runtime, account_id)
            await self._end_processes(runtime, account_id)
            return await self._take_away(runtime, account_id)

    async def _take_away(self, runtime: str, account_id: str) -> Stayed:
        """Take an account's directory, record and key away, or none of them: where the record stays, nothing need be written to undo it."""
        directory = self._root() / account_id
        # (Not among those that are to be removed yet: another account's removal clears these away.)
        leaving = directory.with_name(f"{account_id}{_LEAVING}")

        def move(source: Path, target: Path) -> None:
            with contextlib.suppress(FileNotFoundError):
                os.rename(source, target)

        def clear() -> Stayed:
            stayed, gone = Stayed(), None
            with contextlib.suppress(OSError):
                # (Here, where nobody else clears it away: whoever removed it is to be told.)
                if leaving.exists():
                    stayed = _carry_off(leaving)
                gone = _set_aside(leaving)
            _remove_set_aside(leaving.parent)
            rest = next((each for each in (gone, leaving) if each is not None and each.exists()), None)
            return replace(stayed, undeleted=str(rest)) if rest is not None and not stayed.later else stayed

        async def see_through() -> Stayed:
            # The account is gone: what cannot be taken away now is as the host starts again (``_read_table``).
            try:
                await self._put_key(account_id, None)
            except (OSError, AccountRefused) as exc:
                logger.warning("the key of a removed account could not be taken away yet (%s)", type(exc).__name__)
            finally:
                stayed = await asyncio.to_thread(clear)
            return stayed

        try:
            try:
                await to_thread_through_cancellation(move, directory, leaving)
            except OSError as exc:
                # Windows does not let go of a directory a program has files open in.
                raise AccountRefused("account_in_use", used_by=[]) from exc
            await self._change(lambda table: table.without(runtime, (account_id,)))
        except BaseException:
            if any(kept.id == account_id for kept in (await self._read()).of(runtime)):
                await asyncio.to_thread(move, leaving, directory)
            else:
                await see_through()
            raise
        return await see_through()

    # -- working with one ----------------------------------------------------

    async def _environment_for(self, account: Account) -> dict[str, str]:
        environment = dict(self._environment())
        if account.login == LOGIN_OWN:
            return environment
        ways, key = self._ways(account.runtime), None
        if account.login == LOGIN_HOST:
            directory = host_directory(self._root(), account.runtime)

            def make() -> None:
                for path in {directory, *map(Path, host_variables(ways, directory).values())}:
                    path.mkdir(mode=0o700, parents=True, exist_ok=True)

            await asyncio.to_thread(make)
            return host_environment(ways, environment, directory)
        if account.login == LOGIN_KEY:
            async with self._lock:
                key = (await asyncio.to_thread(self._read_keys)).get(account.id)
            if not key:
                raise AccountRefused("account_needs_login")
        directory = await asyncio.to_thread(_make_directory, self._root(), account, ways)
        return environment_of(ways, environment, directory, key)

    def points_at(self, runtime: str, account_id: str) -> dict[str, str]:
        """Return the variables that say where a registered account's directory is, whatever state the account is in. Makes nothing, and looks at nothing."""
        if account_id == HOST:
            return host_variables(self._ways(runtime), host_directory(self._root(), runtime))
        return variables_of(self._ways(runtime), self._root() / account_id)

    async def environment(self, runtime: str, account_id: str) -> dict[str, str]:
        """Return the environment a kind's process is started with to work as an account.

        Raises ``AccountRefused``: ``account_gone`` for one that was removed,
        ``account_needs_login`` for one that is being signed in to, or that
        someone else is signed in to. One that was seen not to be signed in
        is tried: the user may have done it since, and its agent says so if not.
        One that is being changed just now is waited for.
        """
        if account_id == HOST:
            return await self._environment_for(await self.account(runtime, account_id))
        async with self._change_of(runtime, account_id):
            try:
                account = await self.account(runtime, account_id)
            except AccountRefused as exc:
                raise AccountRefused("account_gone") if exc.code == "no_account" else exc from None
            if account.state == STATE_REFUSED:
                raise AccountRefused("account_gone")
            if account.state == STATE_SIGNING_IN or account.code in _HELD:
                raise AccountRefused("account_needs_login")
            return await self._environment_for(account)

    async def note_used(self, runtime: str, account_id: str) -> None:
        """Write down that a session is begun with an account: it is the one used where none is named."""
        now = self._clock()

        def used(table: _Table) -> _Table:
            if account_id == HOST:
                return replace(table, last_used={**table.last_used, runtime: HOST})
            account = next((item for item in table.of(runtime) if item.id == account_id), None)
            if account is None:
                return table
            # It took a session: whoever was seen not to be signed in has done it since.
            state = STATE_UNKNOWN if account.state == STATE_NEEDS_LOGIN else account.state
            table = table.with_account(replace(account, last_used_at=now, state=state))
            return replace(table, last_used={**table.last_used, runtime: account_id})

        self._ways(runtime)
        await self._change(used)

    async def note_not_signed_in(self, runtime: str, account_id: str) -> None:
        """Write down that an account's agent refused to work, as nobody is signed in to it."""
        with contextlib.suppress(AccountRefused):
            await self._update(
                runtime, account_id,
                lambda now: now if now.state in (STATE_SIGNING_IN, STATE_REFUSED) else replace(now, state=STATE_NEEDS_LOGIN),
            )

    async def note_quota(self, runtime: str, account_id: str, answer: Any) -> None:
        """Write down what is left of an account's quota, as its agent told it while it worked (``quota/status_update``)."""
        pools = standings.read_quota(answer)
        if pools is None:
            return
        now = self._clock()

        def noted(account: Account) -> Account:
            had = account.quota
            left = standings.told_since(had, pools)
            if had is not None and had.get("pools") == left:
                read_at = had.get("read_at")
                if isinstance(read_at, (int, float)) and 0 <= now - read_at < _QUOTA_WRITE_SECONDS:
                    return account
            return replace(account, quota={"read_at": now, "pools": left})

        with contextlib.suppress(AccountRefused):
            await self._update(runtime, account_id, noted)

    async def close(self) -> None:
        """Stop waiting for what is under way; a window the user signs in in stays open."""
        tasks = [*self._waiting.values(), *self._asking.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._waiting.clear()
        self._asking.clear()
