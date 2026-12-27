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

"""The accounts of the runtimes that are given some, as the host and its pages use them.

Design document ``07``. The accounts themselves, their directories and
their sign-ins are the runtimes' own matter (``RuntimeAccounts``); what the
host adds is what it alone knows: which sessions work with one, and which
of them are at it just now. Nothing here goes by the name of a runtime.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from nekopower.runtime_drivers import HOST_ACCOUNT, AccountRefused, RuntimeAccounts, Stayed, accounts_of

logger = logging.getLogger(__name__)

# How many of the sessions that work with an account a page is told of.
USED_BY_MAX = 20
# How many are looked at for those: the ones put away are passed over.
_LOOKED_AT = 200
# The account every runtime that is given some has: the sign-in the user had there already.
OWN = "own"
_BY_KEY = "key"

_WITH_ACCOUNT = (
    "FROM sessions s WHERE COALESCE(NULLIF(s.runtime, ''), s.wanted_runtime) = ? "
    # One begun before accounts were kept works with the user's own sign-in.
    "AND (s.account = ? OR (? = 'own' AND s.account = '' AND COALESCE(s.runtime, '') != '')) "
)
_NOT_OUTSIDE = " AND s.kind != 'outside'"


def _using(conn: sqlite3.Connection, runtime: str, account_id: str, most: int = -1, *, outside: bool = True) -> list[str]:
    """The sessions that work with an account, the one last in use first (``most`` of them); those put away among them.

    Without ``outside``, none that the user goes on with from another program.
    """
    return [str(row["id"]) for row in conn.execute(
        f"SELECT s.id {_WITH_ACCOUNT} AND s.status != 'cleared'{'' if outside else _NOT_OUTSIDE} "
        "ORDER BY s.last_active_at DESC, s.rowid DESC LIMIT ?",
        (runtime, account_id, account_id, most),
    )]


def _at_work(conn: sqlite3.Connection, runtime: str, account_id: str) -> list[dict[str, Any]]:
    """The sessions that work with an account and have a commission under way."""
    return [
        {"session_id": str(row["id"]), "name": str(row["name"] or ""), "state": str(row["state"])}
        for row in conn.execute(
            "SELECT s.id, s.name, (SELECT c.status FROM commissions c WHERE c.session_id = s.id "
            "AND c.status IN ('working', 'waiting_user') LIMIT 1) AS state "
            f"{_WITH_ACCOUNT} AND state IS NOT NULL ORDER BY s.last_active_at DESC LIMIT ?",
            (runtime, account_id, account_id, USED_BY_MAX),
        )
    ]


class FamiliarAccounts:
    """What the host does with the accounts of its runtimes.

    ``rows`` returns the rows of sessions by their ids, as the pages have
    them; ``instance`` a runtime by its name, where it was created.
    """

    def __init__(
        self,
        ledger: Any,
        drivers: Mapping[str, Any],
        *,
        rows: Callable[[Iterable[str]], Awaitable[Mapping[str, Mapping[str, Any]]]],
        instance: Callable[[str], Any],
        let_go_of_outside: Callable[[str, str], Awaitable[None]] | None = None,
        host_model: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        # Returns the model task agents use that the user set up with the host (``role_models.Choice``).
        self._host_model = host_model
        self._ledger = ledger
        self._drivers = drivers
        self._rows = rows
        self._instance = instance
        # Ends what is up for an account to look at the sessions it has (``outside.py``).
        self._let_go_of_outside = let_go_of_outside
        for book in self._books():
            book.bind(working=self._working, let_go=self._let_go)

    def _books(self) -> list[RuntimeAccounts]:
        """Each of what holds accounts, once: runtimes may share one."""
        books: list[RuntimeAccounts] = []
        for driver in self._drivers.values():
            book = accounts_of(driver)
            if book is not None and all(book is not other for other in books):
                books.append(book)
        return books

    def of(self, runtime: str) -> RuntimeAccounts:
        """Return where a runtime's accounts are; raises ``LookupError`` for no optional runtime, ``AccountRefused`` for one that is given none."""
        if runtime not in self._drivers:
            raise LookupError(runtime)
        book = accounts_of(self._drivers[runtime])
        if book is None:
            raise AccountRefused("accounts_none")
        return book

    async def _working(self, runtime: str, account_id: str) -> list[dict[str, Any]]:
        return await self._ledger.run(lambda conn: _at_work(conn, runtime, account_id))

    async def _let_go(self, runtime: str, account_id: str) -> bool:
        running = self._instance(runtime)
        if running is not None and not await running.let_go_of(account_id):
            return False
        if self._let_go_of_outside is not None:
            await self._let_go_of_outside(runtime, account_id)
        return True

    # -- the model the user set up with the host ---------------------------

    async def host_model(self, runtime: str) -> dict[str, Any] | None:
        """Return how a runtime stands to the model the user set up with the host; None for one that can use none.

        ``{"model", "code"}``: what that model is called, and why it cannot
        be used there just now (``accounts.host_model_refusal``), None where
        it can. It is the one the built-in runtime works with.
        """
        from nekopower.acp.accounts import host_model_refusal

        book = accounts_of(self._drivers[runtime]) if self._host_model is not None and runtime in self._drivers else None
        way = book.host_way(runtime) if book is not None else None
        if way is None:
            return None
        try:
            choice = await self._host_model()
        except Exception:  # noqa: BLE001 - what is set up cannot be read: none can be used, and the rest of the page stands
            logger.warning("the model set up with the host could not be read", exc_info=True)
            choice = None
        config = choice.config if choice is not None else None
        return {
            "model": str((config or {}).get("model") or "") or None,
            "code": host_model_refusal(way, config, free=choice is not None and choice.free),
        }

    async def default(self, runtime: str) -> str:
        """Return the account that is used where none is named: the one used last, where it can be used.

        The user's own sign-in in place of the host's model where that
        cannot be used just now; and that model where no account of the
        runtime's can be worked with before somebody signs in, whichever
        was used last.
        """
        book = self.of(runtime)
        used, host = await book.default(runtime), await self.host_model(runtime)
        usable = host is not None and host["code"] is None
        if used == HOST_ACCOUNT:
            return used if usable else OWN
        if usable and (await book.summary(runtime) or {}).get("signed_in") == "no":
            return HOST_ACCOUNT
        return used

    # -- what a page is told ----------------------------------------------

    async def summary(self, runtime: str) -> dict[str, Any] | None:
        """What the list of runtimes says of a runtime's accounts; None for one that is given none, or whose cannot be read.

        ``host``: how it stands to the host's model (``host_model``). Where
        it can use that, nobody has to sign in to it.
        """
        driver = self._drivers.get(runtime)
        book = accounts_of(driver) if driver is not None else None
        if book is None:
            return None
        try:
            told, host = await book.summary(runtime), await self.host_model(runtime)
            if told is None:
                return None
            if host is None:
                return told
            signed_in = "yes" if host["code"] is None else told["signed_in"]
            return {**told, "default": await self.default(runtime), "signed_in": signed_in, "host": host}
        except AccountRefused:
            # Its own page says what is the matter; the list of all the others is not held up by it.
            return None

    async def named(self, runtime: str | None, account_id: str | None) -> dict[str, Any] | None:
        """The account a session works with, as its row has it; None where it has none."""
        if not runtime or not account_id:
            return None
        try:
            account = await self.of(runtime).account(runtime, account_id)
        except LookupError:
            return {"id": account_id, "name": ""}
        except AccountRefused as exc:
            return {"id": account_id, "name": "", **({"gone": True} if exc.code == "no_account" else {})}
        if account.id == HOST_ACCOUNT:
            return {"id": account_id, "name": "", "host": True}
        # (One it is given a key for is not signed in to: a page says something else where it is refused.)
        return {"id": account_id, "name": account.shown_name, **({"key": True} if account.login == _BY_KEY else {})}

    async def left(self, runtime: str, account_id: str) -> dict[str, Any] | None:
        """``{"id", "name", "quota"}`` of an account, as its agent last told it; None where nothing is known of what is left of it."""
        try:
            account = await self.of(runtime).account(runtime, account_id)
        except (LookupError, AccountRefused):
            return None
        return {"id": account.id, "name": account.shown_name, "quota": account.quota} if account.quota else None

    async def view(self, runtime: str, account: Any, *, outside: bool = True) -> dict[str, Any]:
        """An account as a page gets it, with the sessions that work with it (not those put away; without ``outside``, none of another program)."""
        using = await self._ledger.run(lambda conn: _using(conn, runtime, account.id, _LOOKED_AT, outside=outside))
        rows = await self._rows(using) if using else {}
        used_by = [
            {"session_id": session_id, "name": row.get("name") or "", "state": row.get("state") or "asleep"}
            for session_id in using
            if (row := rows.get(session_id)) is not None and not row.get("archived")
        ]
        return self.of(runtime).to_json(account, used_by[:USED_BY_MAX])

    async def listing(self, runtime: str, *, outside: bool = True) -> dict[str, Any]:
        """``{"accounts", "default"}`` of a runtime, as they were last known; nothing is asked of its program.

        The last of them is the host's model, for a runtime that can use one
        (``login`` ``host``, with ``model``, and ``code`` where it cannot
        just now).
        """
        book = self.of(runtime)
        accounts, host = await book.accounts(runtime), await self.host_model(runtime)
        listed = [await self.view(runtime, account, outside=outside) for account in accounts]
        if host is not None:
            row = await self.view(runtime, await book.account(runtime, HOST_ACCOUNT), outside=outside)
            listed.append({**row, **host})
        return {"accounts": listed, "default": await self.default(runtime)}

    async def rename(self, runtime: str, account_id: str, name: str) -> Any:
        """Give an account another name, which the rows of the sessions that work with it have from then on."""
        account = await self.of(runtime).rename(runtime, account_id, name)
        await self._shown_changed(runtime, account_id)
        return account

    async def remove(self, runtime: str, account_id: str) -> Stayed:
        """Remove an account; the rows of the sessions that work with it say so. Returns where what was put aside of its sessions is now."""
        stayed = await self.of(runtime).remove(runtime, account_id)
        await self._shown_changed(runtime, account_id)
        return stayed

    async def _shown_changed(self, runtime: str, account_id: str) -> None:
        using = await self._ledger.run(lambda conn: _using(conn, runtime, account_id))
        await self._ledger.note_shown_changed(using, "account")

    async def check_named(self, runtime: str, account_id: str) -> None:
        """Raise ``AccountRefused`` where a session cannot be made to work with an account: there is none such."""
        try:
            account = await self.of(runtime).account(runtime, account_id)
        except LookupError:
            # Nobody named a runtime, or one that is given no accounts.
            raise AccountRefused("no_account") from None
        host = await self.host_model(runtime) if account_id == HOST_ACCOUNT else None
        if host is not None and host["code"] is not None:
            raise AccountRefused(host["code"])
        if account.state == "refused":
            raise AccountRefused("no_account")

    async def note_named(self, runtime: str, account_id: str) -> None:
        """Write down that the user had a session work with the host's model: it is the one used where none is named from then on.

        Of any other account its driver writes that down as a session
        begins with it. This one is taken by itself as well, while nobody
        is signed in: then it goes as soon as somebody is, since what it
        uses is paid for apart.
        """
        if account_id != HOST_ACCOUNT:
            return
        try:
            await self.of(runtime).note_used(runtime, account_id)
        except (AccountRefused, OSError):
            logger.warning("that the host's model is to be used in %s could not be written down", runtime, exc_info=True)

    async def close(self) -> None:
        for book in self._books():
            await book.close()
