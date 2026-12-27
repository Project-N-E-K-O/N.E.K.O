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

"""What the console pages read and change of the task agents: routes of the agent process.

The console (``frontend/plugin-manager``) is served by the plugin server and
talks to that server only; the plugin server passes ``/console/...`` on to
here (``plugin/server/routes/console_proxy.py``). Every route asks for the
token of this launch in ``X-CSRF-Token``: the plugin server adds it after
its own check that the request comes from a page of this application. A
page of another site that posts to this port has no way to read the token,
so it cannot change a permission or have dsh installed.

The router is built by ``build_console_router`` from what it needs (how to
get the host, the token), so that it is tested without the agent process:
this module imports nothing of it.

A refusal carries ``{"code": ...}`` as its detail; the page shows the text
it has for the code, in the user's language.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import secrets
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from utils.deployment import is_remote_backend_deployment

logger = logging.getLogger(__name__)

TOKEN_HEADER = "X-CSRF-Token"
# How long the sizes of the directories are added up for, all of them
# together; what was not reached by then is reported as not measured.
_SIZE_BUDGET_SECONDS = 1.5
# The categories the permission table shows a row for. The setting of the
# MCP servers is not among them: it is shown with the servers (``/mcp``).
_SHOWN_CATEGORIES: tuple[str, ...] = (
    "workdir_files", "outside_read", "outside_write", "run_command",
    "keyboard_mouse", "browser", "headless_browser", "plugin_entry", "managed_delivery", "github_pr", "other", "open_session",
    # Another member for work that waits for a busy one: set here as well, or what was
    # allowed for good from its question could not be taken back.
    "open_beside",
    # Starting or reloading a plugin a familiar writes in the plugin workbench.
    "plugin_run",
)
# What may become of work that waits for a member busy with something else (``beside``
# of the landing settings): the user is asked, another member is opened, it waits.
_BESIDE_CHOICES: tuple[str, ...] = ("ask", "open", "queue")
_UNSET = object()
# No setting of a page is a number beyond this; the largest number a row of the ledger is counted by.
_NUMBER_MAX = 10**15
# Why dsh's plugins cannot be changed right now, rather than as asked.
_PLUGIN_CONFLICTS = frozenset({"dsh_plugin_busy", "dsh_plugin_locked", "dsh_plugin_profile", "dsh_not_installed"})
_ROW_MAX = 2**63 - 1
# The longest text a page may send for one field (rules, an entry): what
# is kept is a file a person wrote, not a store of documents.
_TEXT_LIMIT = 200_000
# How many questions an answer may name, and how many options of each: far more than one call asks.
_SELECTED_LIMIT = 64
# The most numbers of its own a page may name as it takes something back.
_OWN_LIMIT = 500
# How long the route that takes an answer waits for the sentence added to it to be passed on. The
# answer is in by then; a page that waited longer would be told by its server that the request
# timed out, and take the answer for one whose fate is not known.
_NOTE_WAIT_SECONDS = 4.0
# The sentences still being passed on after their route has answered, kept referenced until done.
_notes_on_their_way: "set[asyncio.Future[Any]]" = set()
# How many entries of a journal a page is given at a time when it does not say, and at most.
_JOURNAL_PAGE = 80
_JOURNAL_PAGE_MAX = 500
# How often a connection that is told nothing is sent a line all the same, in seconds: no part
# of the way between it and the page takes it for one that was left.
_STREAM_BEAT_SECONDS = 15.0
# How many sessions one connection may follow.
_STREAM_SESSIONS_MAX = 64


def _note_passed_on(task: "asyncio.Future[Any]") -> None:
    _notes_on_their_way.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning(
            "a sentence added to an answer could not be passed on (exc_type=%s)", type(task.exception()).__name__
        )


def _stop_after_answer_done(task: "asyncio.Future[Any]") -> None:
    _notes_on_their_way.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning(
            "an answer and the stop that was to follow it did not both go through (exc_type=%s)",
            type(task.exception()).__name__,
        )
# The longest words a page may look for in what was said.
_QUERY_LIMIT = 500


class _LettingGo(StreamingResponse):
    """A stream that calls ``on_end`` however it ends: also where the page went before its first piece was asked
    for (a generator never begun runs no ``finally`` of its own, and the server does not close it)."""

    def __init__(self, content: Any, *, on_end: Callable[[], None], **more: Any) -> None:
        super().__init__(content, **more)
        self._on_end = on_end

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._on_end()


# How long giving up an installation is waited for: less than the server in front of this one waits for an answer.
_CANCEL_WAIT_SECONDS = 20.0


def _refuse(status: int, code: str, **more: Any) -> HTTPException:
    return HTTPException(status, {"code": code, **more})


# Why something of an account or of partners is refused, by the status the page gets with the code; 400 for any other.
_CODED_STATUS = {
    "no_account": 404,
    "account_own": 409,
    "account_in_use": 409,
    "account_confirm": 409,
    "account_busy": 409,
    "runtime_not_installed": 409,
    "accounts_unreadable": 500,
    "partners_child": 409,
    "partners_archived": 409,
}


def _is_coded(exc: ValueError) -> bool:
    """Whether what was refused says why by a code of its own: of an account (``AccountRefused``), of partners (``PartnersRefused``)."""
    return isinstance(getattr(exc, "code", None), str) and isinstance(getattr(exc, "more", None), dict)


def _coded_refusal(exc: Any) -> HTTPException:
    """Return the refusal of such; raises anything else again."""
    if not _is_coded(exc):
        raise exc
    return _refuse(_CODED_STATUS.get(exc.code, 400), exc.code, **exc.more)


def _error_code(text: Any) -> str | None:
    """Return which kind of failure dsh's last error was, for the page to word it."""
    if not text:
        return None
    text = str(text)
    if "not released for this platform" in text:
        return "dsh_platform"
    if "could not be downloaded" in text:
        return "dsh_download"
    if "in use" in text:
        return "dsh_in_use"
    return "dsh_install"


def _measure(paths: list[Path | None], budget: float) -> list[tuple[int | None, bool]]:
    """Blocking: return ``(bytes, whole)`` for each directory; None for one that is not there."""
    deadline = time.monotonic() + budget
    measured: list[tuple[int | None, bool]] = []
    for path in paths:
        if path is None or not path.is_dir():
            measured.append((None, True))
            continue
        total, whole = 0, True

        def _on_walk_error(_exc: OSError) -> None:
            nonlocal whole
            whole = False

        try:
            for directory, _names, files in os.walk(path, onerror=_on_walk_error):
                if time.monotonic() > deadline:
                    whole = False
                    break
                for name in files:
                    try:
                        total += os.lstat(os.path.join(directory, name)).st_size
                    except OSError:
                        whole = False
                        continue
        except OSError:
            whole = False
        measured.append((total, whole))
    return measured


def _format_inline_content_disposition(filename: str | None) -> str:
    """Build a Latin-1-safe ``Content-Disposition`` header with RFC 5987 UTF-8 filename."""
    raw_name = Path(str(filename or "image").replace("\\", "/")).name
    cleaned = "".join(ch for ch in raw_name if ch >= " " and ch != "\x7f").strip()
    if not cleaned or cleaned in (".", ".."):
        cleaned = "image"
    cleaned = cleaned[:120]
    stem, dot, ext = cleaned.rpartition(".")
    if not dot or not stem:
        stem, ext = cleaned, ""
    ascii_stem = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_"
        for ch in stem
    ).strip("._")
    ascii_ext = "".join(ch for ch in ext if ch.isascii() and ch.isalnum())[:16]
    ascii_name = f"{(ascii_stem or 'image')[:100]}{('.' + ascii_ext) if ascii_ext else ''}"
    utf8_name = "".join(ch if (ch.isalnum() or ch in "._- ") else "_" for ch in cleaned).strip() or ascii_name
    encoded = quote(utf8_name, safe="._-")
    if utf8_name == ascii_name and encoded == ascii_name:
        return f'inline; filename="{ascii_name}"'
    return f'inline; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}'


def _ids_in(told: Any) -> Iterator[str]:
    """The ids of the sessions and commissions something told to a page is about, wherever in it they stand."""
    if isinstance(told, dict):
        for name, value in told.items():
            if isinstance(value, str):
                if name in ("id", "task_id") or name.endswith(("session_id", "commission_id")):
                    yield value
            else:
                yield from _ids_in(value)
    elif isinstance(told, (list, tuple)):
        for each in told:
            yield from _ids_in(each)


def brings_token(request: Request, expected: str) -> bool:
    """Whether a request has the token ``expected`` in ``X-CSRF-Token``; never where none is expected."""
    given = request.headers.get(TOKEN_HEADER) or ""
    return bool(expected) and secrets.compare_digest(given.encode(), expected.encode())


def build_console_router(
    get_host: Callable[[], Awaitable[Any]],
    token: Callable[[], str],
    *,
    open_directory: Callable[[Path], None] | None = None,
    pick_directory: Callable[[str], str | None] | None = None,
    character: Callable[[], Awaitable[str | None]] | None = None,
    switches: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    read_browser: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    write_browser: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    close_browser: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    free_quota: Callable[[bool | None], Awaitable[dict[str, Any]]] | None = None,
) -> APIRouter:
    """Return the ``/console`` routes over the host ``get_host`` gives.

    ``token`` returns what ``X-CSRF-Token`` has to be. ``open_directory``
    shows a directory in the system's file manager (``utils.native_directory``
    by default); ``pick_directory`` shows the system's dialog for choosing
    a folder, starting at the directory it is given, and returns what was
    chosen or None when the user closed it. ``character`` returns the name
    of the character the user is with now, whose task agent a new one is
    when the page does not say. ``switches`` returns where the switches of the agent
    process stand; ``read_browser`` and ``write_browser`` are its routes for
    the browser settings. Without them those routes answer 404: a host on
    its own has no switches. ``free_quota`` tells where today's free quota
    stands (``get_agent_quota_status``, only looked at), given whether the
    model asked about is the free one; without it none is shown.
    """

    def authorized(request: Request) -> None:
        if not brings_token(request, token() or ""):
            raise _refuse(403, "forbidden")

    def parse_finite_float(raw: Any, field: str) -> float | None:
        if raw is None:
            return None
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise _refuse(400, "bad_number", field=field)
        try:
            num = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise _refuse(400, "bad_number", field=field) from None
        if not math.isfinite(num):
            raise _refuse(400, "bad_number", field=field)
        return num

    def nearby() -> bool:
        """Whether a page is told of the sessions the user has in other programs: not one on another computer (``told_there``)."""
        return not is_remote_backend_deployment()

    async def told_there(request: Request) -> None:
        """Refuse a page on another computer whatever it asks of a session the user has in another program, or of work done in one.

        What the account this runs as has in other programs is not that
        page's user's. A route that lists several leaves them out: before it
        cuts off (``outside``), or of what it read (``of_here``).
        """
        asked = [value for name, value in request.path_params.items() if name in ("session_id", "commission_id")]
        if asked and not nearby() and await (await get_host()).outside.records.elsewhere(asked):
            raise _refuse(501, "remote_backend")

    async def told_of_here(host: Any, ids: list[str | None]) -> None:
        """``told_there``, of what is not named in the path."""
        about = [each for each in ids if each]
        if about and not nearby() and await host.outside.records.elsewhere(about):
            raise _refuse(501, "remote_backend")

    async def of_here(host: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """``rows``; for a page on another computer without those about a session the user has in another program (``told_there``)."""
        if nearby():
            return rows
        about = [set(_ids_in(row)) for row in rows]
        theirs = await host.outside.records.elsewhere({each for ids in about for each in ids})
        return [row for row, ids in zip(rows, about, strict=True) if not ids & theirs]

    router = APIRouter(prefix="/console", dependencies=[Depends(authorized), Depends(told_there)])
    # The download that was started from here, and why the last one failed
    # when the installation itself does not say (dsh was in use).
    installs: dict[str, dict[str, Any]] = {}

    # -- the switches, and the browser the tools use -----------------------
    #
    # Read here; a switch is changed through the main server
    # (``/api/agent/command``), which keeps its sessions in step.

    @router.get("/switches")
    async def get_switches() -> dict[str, Any]:
        """Return where the switches stand and why a capability is not ready. Nothing is used up by reading."""
        if switches is None:
            raise _refuse(404, "no_switches")
        return {"success": True, "switches": await switches()}

    @router.get("/browser")
    async def get_browser() -> dict[str, Any]:
        """Return which browser the browser tools use and how, with the browsers found on this computer."""
        if read_browser is None:
            raise _refuse(404, "no_switches")
        return {"success": True, **(await read_browser())}

    @router.post("/browser")
    async def set_browser(payload: dict[str, Any]) -> dict[str, Any]:
        """Change which browser the browser tools use and how."""
        if write_browser is None:
            raise _refuse(404, "no_switches")
        try:
            changed = await write_browser(payload or {})
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
            raise _refuse(400, "bad_browser_setting", message=str(exc.detail)) from None
        return {"success": True, **{key: value for key, value in changed.items() if key != "success"}}

    @router.post("/browser/close")
    async def close_visible_browser() -> dict[str, Any]:
        """Close the N.E.K.O.-owned visible browser window, or detach cleanly from an attached browser."""
        if close_browser is None:
            raise _refuse(404, "no_browser_control")
        result = await close_browser()
        return {"success": True, **{key: value for key, value in result.items() if key != "success"}}

    # -- the runtime ------------------------------------------------------

    def install_of(name: str) -> dict[str, Any]:
        """The installing of a runtime: the task at it, and why the last one came to nothing (``why``: its code, and what goes with that)."""
        return installs.setdefault(name, {"task": None, "error": None, "why": None})

    async def start_install(host: Any, name: str, **how: Any) -> None:
        """Start downloading and installing a runtime, unless that is under way. Its status says how far it is."""
        install = install_of(name)
        running = install["task"]
        if running is not None and not running.done():
            return
        install["error"] = install["why"] = None

        async def work() -> None:
            try:
                await host.install_runtime(name, **how)
            except Exception as exc:  # noqa: BLE001 - shown to the user by the next status
                install["error"] = str(exc)
                code, facts = getattr(exc, "code", None), getattr(exc, "facts", None)
                if isinstance(code, str):
                    # With how it was to come: the next press may be for the other way, which is to be said then.
                    install["why"] = {**(facts if isinstance(facts, dict) else {}), "code": code, **{key: True for key, asked in how.items() if asked}}
                logger.warning("installing %s failed (exc_type=%s)", name, type(exc).__name__)

        install["task"] = asyncio.create_task(work())

    async def uninstall(host: Any, name: str, *, purge: bool) -> None:
        """Remove a runtime; refused while it is downloaded, and where it says itself why it is not removed.

        The codes of dsh are those its page has words for; any other
        runtime is refused with its name, its own code where it has one, and what it said.
        """
        install = install_of(name)
        running = install["task"]
        if running is not None and not running.done():
            raise _refuse(409, "dsh_downloading" if name == "dsh" else "runtime_installing", runtime=name)
        try:
            await host.uninstall_runtime(name, purge=purge)
        except Exception as exc:  # noqa: BLE001 - a runtime's own error, imported nowhere here
            if isinstance(exc, LookupError) or not host.runtime_refused(name, exc):
                raise
            said = getattr(exc, "code", None)
            code = (_error_code(str(exc)) or "dsh_install") if name == "dsh" else said if isinstance(said, str) else "runtime_refused"
            raise _refuse(409, code, runtime=name, message=str(exc)) from None
        install["error"] = install["why"] = None

    def under_way() -> set[str]:
        """The runtimes being installed. Looked at before what there is of them: where one is done in between, a page is
        told that it is still coming, and asks again; the other way round it would be told of neither."""
        return {name for name, install in installs.items() if install["task"] is not None and not install["task"].done()}

    def with_install(item: dict[str, Any], coming: set[str]) -> dict[str, Any]:
        """A runtime as the host lists it, with whether it is being installed (``under_way``) and why the last try came to nothing."""
        install = install_of(item["name"])
        installing = item["name"] in coming
        return {
            **item, "installing": installing,
            "install_error": None if installing else install["error"], "install_problem": None if installing else install["why"],
        }

    async def runtimes_view(host: Any) -> dict[str, Any]:
        coming = under_way()
        listed = await host.runtimes()
        return {"success": True, **listed, "runtimes": [with_install(item, coming) for item in listed["runtimes"]]}

    @router.get("/runtimes")
    async def list_runtimes() -> dict[str, Any]:
        """Return every runtime a task agent may run in, what each can do, and the one new work goes to."""
        return await runtimes_view(await get_host())

    @router.post("/runtimes/default")
    async def set_default_runtime(payload: dict[str, Any]) -> dict[str, Any]:
        """Set the runtime new work goes to when nothing says otherwise: ``runtime`` is its name."""
        host = await get_host()
        try:
            await host.set_default_runtime(str((payload or {}).get("runtime")))
        except ValueError:
            raise _refuse(400, "bad_preference") from None
        return await runtimes_view(host)

    async def optional_runtime(host: Any, name: str) -> dict[str, Any]:
        """An optional runtime with what its installation says of itself; 404 for any other name."""
        coming = under_way()
        try:
            return with_install(await host.runtime_status(name), coming)
        except LookupError:
            raise _refuse(404, "no_runtime") from None

    @router.get("/runtimes/{name}")
    async def get_one_runtime(name: str) -> dict[str, Any]:
        """Return an optional runtime, with what its installation says of itself."""
        return {"success": True, "runtime": await optional_runtime(await get_host(), name)}

    # -- the accounts of a runtime that is given some -------------------------

    async def with_accounts(name: str, what: Callable[[Any, Any], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        """Do something with a runtime's accounts: ``what`` gets the host's and the runtime's; what it refuses is refused here."""
        accounts = (await get_host()).accounts
        try:
            return {"success": True, **await what(accounts, accounts.of(name))}
        except LookupError:
            raise _refuse(404, "no_runtime") from None
        except ValueError as exc:
            raise _coded_refusal(exc) from None

    def begun(sign_in: Any) -> dict[str, Any]:
        return {"window": sign_in.window, "command": sign_in.command, "then": sign_in.then}

    @router.get("/runtimes/{name}/accounts")
    async def list_accounts(name: str) -> dict[str, Any]:
        """Return a runtime's accounts as they were last known, and which one is used where none is named."""
        async def read(accounts: Any, _book: Any) -> dict[str, Any]:
            return await accounts.listing(name, outside=nearby())

        return await with_accounts(name, read)

    @router.post("/runtimes/{name}/accounts")
    async def add_account(name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Register an account: with ``login`` ``subscription`` the user signs in to it in a window; with ``key`` it is given one.

        No sign-in goes through here, and a key that is given is never handed out again.
        """
        payload = payload or {}
        called = text_of(payload, "name") or ""

        async def add(accounts: Any, book: Any) -> dict[str, Any]:
            if payload.get("login") == "key":
                return {"account": await accounts.view(name, await book.add_key(name, payload, name=called), outside=nearby())}
            if payload.get("login") != "subscription":
                raise _refuse(400, "bad_text", field="login")
            sign_in = await book.add_subscription(name, name=called, understood=payload.get("understood") is True)
            return {"account": await accounts.view(name, sign_in.account, outside=nearby()), **begun(sign_in)}

        return await with_accounts(name, add)

    @router.post("/runtimes/{name}/accounts/{account_id}/check")
    async def check_account(name: str, account_id: str) -> dict[str, Any]:
        """Ask the runtime's program who is signed in to an account and what is left of it. No model is asked."""
        async def check(accounts: Any, book: Any) -> dict[str, Any]:
            return {"account": await accounts.view(name, await book.check(name, account_id), outside=nearby())}

        return await with_accounts(name, check)

    @router.post("/runtimes/{name}/accounts/{account_id}/login")
    async def sign_in_again(name: str, account_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Open the window for signing in to an account again; of one with a key, change what of it is given."""
        async def sign_in(accounts: Any, book: Any) -> dict[str, Any]:
            if (await book.account(name, account_id)).login == "key":
                return {"account": await accounts.view(name, await book.change_key(name, account_id, payload or {}), outside=nearby())}
            started = await book.sign_in(name, account_id)
            return {"account": await accounts.view(name, started.account, outside=nearby()), **begun(started)}

        return await with_accounts(name, sign_in)

    @router.patch("/runtimes/{name}/accounts/{account_id}")
    async def rename_account(name: str, account_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Change what the user calls an account; an empty ``name`` leaves it with the address it is signed in with."""
        called = text_of(payload or {}, "name", required=True)

        async def rename(accounts: Any, _book: Any) -> dict[str, Any]:
            return {"account": await accounts.view(name, await accounts.rename(name, account_id, called or ""), outside=nearby())}

        return await with_accounts(name, rename)

    @router.delete("/runtimes/{name}/accounts/{account_id}")
    async def remove_account(name: str, account_id: str) -> dict[str, Any]:
        """Remove an account with its directory and its key. Nobody is signed out with its maker.

        ``kept``: where the folders are now that were put aside as its sessions
        came to be shared. There may be some in them that are nowhere else.
        With ``kept_later`` a program has some of it open still: ``kept`` is
        where all of it is once the host has started again.
        ``undeleted``: where the rest of its directory is, where not all of
        that could be removed; its sign-in files may be there still.
        """
        async def remove(accounts: Any, _book: Any) -> dict[str, Any]:
            stayed = await accounts.remove(name, account_id)
            return {**await accounts.listing(name, outside=nearby()), "kept": list(stayed.folders), "kept_later": stayed.later, "undeleted": stayed.undeleted or None}

        return await with_accounts(name, remove)

    @router.post("/runtimes/{name}/install")
    async def install_runtime(name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Start downloading and installing an optional runtime; ``GET /console/runtimes`` says whether it is at it.

        With ``desktop`` only what is missing beside the program the desktop
        app of its maker has: the page says which of the two it showed the size of.
        """
        host = await get_host()
        await optional_runtime(host, name)
        await start_install(host, name, desktop=(payload or {}).get("desktop") is True)
        return await runtimes_view(host)

    @router.get("/runtimes/{name}/install")
    async def get_install(name: str) -> dict[str, Any]:
        """Return how far the installing of an optional runtime is, or why the last one came to nothing.

        ``install`` is what there is to install and how far that is
        (``nekopower.acp.install.AgentPrograms.state``), None for a runtime
        that says so elsewhere. A page may look every second: no program is
        asked anything, but for one of a desktop app that was not seen before.
        """
        host = await get_host()
        coming = under_way()
        try:
            state = await host.runtime_install_state(name)
        except LookupError:
            raise _refuse(404, "no_runtime") from None
        return {"success": True, **with_install({"name": name, "install": state}, coming)}

    @router.post("/runtimes/{name}/install/cancel")
    async def cancel_install(name: str) -> dict[str, Any]:
        """Give up the installing that is under way; answers once what it had fetched is removed. Nothing to give up is no error.

        What it answers is how it stands then: installed, where it was being put in its place already.
        """
        if name in under_way():
            running = install_of(name)["task"]
            running.cancel()
            # A large file that is being unpacked is finished first: the answer says then that it is at it still.
            await asyncio.wait({running}, timeout=_CANCEL_WAIT_SECONDS)
        return await get_install(name)

    @router.post("/runtimes/{name}/uninstall")
    async def uninstall_runtime(name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Remove an optional runtime; with ``purge`` also what it kept."""
        host = await get_host()
        await optional_runtime(host, name)
        await uninstall(host, name, purge=(payload or {}).get("purge") is True)
        return await runtimes_view(host)

    # What follows is about dsh alone: its page, and its plugins.

    async def runtime_view(host: Any) -> dict[str, Any]:
        status = await host.dsh_status()
        install = install_of("dsh")
        running = install["task"]
        if running is not None and not running.done():
            # From the press of the button on, not only once the first bytes arrive.
            status["downloading"] = True
        error = None if status.get("downloading") else status.get("last_error") or install["error"]
        return {
            "success": True,
            "dsh": {**status, "last_error": error, "last_error_code": _error_code(error)},
            # Every runtime new work can go to, for the choice on the same page.
            **{key: value for key, value in (await runtimes_view(host)).items() if key in ("default", "runtimes")},
            # ``plugins``, and what else there is to show of them (``nekopower.dsh.plugins.DshPlugins.overview``).
            **await host.dsh_plugins(),
        }

    @router.get("/runtime")
    async def get_runtime() -> dict[str, Any]:
        """Return which runtime new commissions use, what there is of dsh, and its plugins."""
        return await runtime_view(await get_host())

    @router.post("/runtime/preference")
    async def set_runtime_preference(payload: dict[str, Any]) -> dict[str, Any]:
        """Set the runtime new commissions go to, by name. ``auto``, which an earlier build had, is ``builtin``."""
        host = await get_host()
        try:
            await host.set_dsh_preference(str((payload or {}).get("preference")))
        except ValueError:
            raise _refuse(400, "bad_preference") from None
        return await runtime_view(host)

    @router.post("/runtime/dsh/install")
    async def install_dsh() -> dict[str, Any]:
        """Start downloading and installing dsh; ``GET /console/runtime`` says how far it is."""
        host = await get_host()
        await start_install(host, "dsh")
        return await runtime_view(host)

    @router.post("/runtime/dsh/uninstall")
    async def uninstall_dsh(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Remove dsh; with ``purge`` also what it kept (its sessions, the plugins the user added)."""
        host = await get_host()
        await uninstall(host, "dsh", purge=(payload or {}).get("purge") is True)
        return await runtime_view(host)

    # A change of dsh's plugins takes as long as fetching them does: each
    # route starts it and answers with where things stand, and
    # ``plugin_operation`` of ``GET /console/runtime`` says how it goes.

    async def change_plugins(action: str, package: Any = "", *, confirmed: bool = False) -> dict[str, Any]:
        from nekopower.dsh.profile import DshPluginError

        host = await get_host()
        try:
            await host.dsh.plugin_manager.start(action, package if isinstance(package, str) else "", confirmed=confirmed)
        except DshPluginError as exc:
            status = 409 if exc.code in _PLUGIN_CONFLICTS else 400
            raise _refuse(status, exc.code, message=str(exc)) from None
        return await runtime_view(host)

    @router.post("/runtime/dsh/plugins/install")
    async def install_dsh_plugin(payload: dict[str, Any]) -> dict[str, Any]:
        """Add a plugin to dsh and switch it on: ``package`` is a package of the npm registry or a directory here.

        ``confirmed`` has to be ``true``: the user was told that a plugin
        runs inside dsh with all its rights and no sandbox, and agreed.
        """
        return await change_plugins("install", payload.get("package"), confirmed=payload.get("confirmed") is True)

    @router.post("/runtime/dsh/plugins/remove")
    async def remove_dsh_plugin(payload: dict[str, Any]) -> dict[str, Any]:
        """Remove the plugin ``name`` from dsh."""
        return await change_plugins("remove", payload.get("name"))

    @router.post("/runtime/dsh/plugins/enable")
    async def enable_dsh_plugin(payload: dict[str, Any]) -> dict[str, Any]:
        """Switch the plugin ``name`` on; one the user has not confirmed yet needs ``confirmed``, as for an install."""
        return await change_plugins("enable", payload.get("name"), confirmed=payload.get("confirmed") is True)

    @router.post("/runtime/dsh/plugins/disable")
    async def disable_dsh_plugin(payload: dict[str, Any]) -> dict[str, Any]:
        """Switch the plugin ``name`` off; it stays installed."""
        return await change_plugins("disable", payload.get("name"))

    @router.post("/runtime/dsh/plugins/cancel")
    async def cancel_dsh_plugin() -> dict[str, Any]:
        """Stop the change of the plugins that is under way; what it had done is undone."""
        host = await get_host()
        if not host.dsh.plugin_manager.cancel():
            raise _refuse(409, "dsh_plugin_not_stoppable")
        return await runtime_view(host)

    @router.post("/runtime/dsh/restart")
    async def restart_dsh() -> dict[str, Any]:
        """End dsh now, so that the next commission has its plugins as they are; stops what is at work in it."""
        return await change_plugins("restart")

    # -- permissions ------------------------------------------------------

    async def permissions_view(host: Any) -> dict[str, Any]:
        from nekopower.host.permissions import AUTO_POLICY, MODES

        store = host.permission_store
        snapshot = await store.snapshot()
        rows = []
        for category in _SHOWN_CATEGORIES:
            rows.append({
                "category": category,
                "mode": snapshot["categories"].get(category, "auto"),
                # What "auto" comes to.
                "auto": AUTO_POLICY[category],
            })
        return {
            "success": True,
            "version": store.version,
            "unreadable": bool(snapshot.get("unreadable")),
            "modes": list(MODES),
            "categories": rows,
        }

    @router.get("/permissions")
    async def get_permissions() -> dict[str, Any]:
        """Return every category a page shows, with its setting and what ``auto`` comes to."""
        return await permissions_view(await get_host())

    @router.post("/permissions")
    async def set_permission(payload: dict[str, Any]) -> dict[str, Any]:
        """Set the mode of one category. ``expected_version`` refuses a change made on an older view."""
        from nekopower.host.permissions import MODES, PermissionFileError

        payload = payload or {}
        category, mode = payload.get("category"), payload.get("mode")
        if category not in _SHOWN_CATEGORIES:
            raise _refuse(400, "bad_category")
        if mode not in MODES:
            raise _refuse(400, "bad_mode")
        expected = payload.get("expected_version")
        if expected is not None and (isinstance(expected, bool) or not isinstance(expected, int)):
            raise _refuse(400, "bad_version")
        host = await get_host()
        try:
            changed = await host.permission_store.set_mode(category, mode, expected_version=expected)
        except PermissionFileError:
            raise _refuse(409, "permissions_unreadable") from None
        except OSError as exc:
            # The file could not be written; the setting is still what it was.
            logger.warning("permission setting for %s could not be saved: %s", category, type(exc).__name__)
            raise _refuse(409, "permissions_not_saved") from None
        if not changed:
            raise _refuse(409, "stale")
        return await permissions_view(host)

    # -- the model's window -----------------------------------------------

    @router.get("/window")
    async def get_window() -> dict[str, Any]:
        """Return what sessions of the task agent model are managed for; ``window`` is None without a model."""
        host = await get_host()
        return {"success": True, "window": await host.model_window()}

    @router.post("/window")
    async def set_window(payload: dict[str, Any]) -> dict[str, Any]:
        """Change the window, where a conversation is summed up, how long a session is idle before it is.

        Each of ``context_window``, ``compact_at`` (tokens) and
        ``idle_compact_after`` (seconds) that is given is set; ``null`` goes
        back to the setting. ``idle_compact_on`` (true or false) switches
        summing up idle sessions on or off. ``model_id`` is the ``id``
        of the window the page shows; when the model configured now is
        another (or the same name at another address), nothing is
        changed and the answer is 409 ``stale``.
        """
        payload = payload or {}
        changes: dict[str, Any] = {}
        if "idle_compact_on" in payload:
            if not isinstance(payload["idle_compact_on"], bool):
                raise _refuse(400, "bad_flag", field="idle_compact_on")
            changes["idle_compact_on"] = payload["idle_compact_on"]
        for name in ("context_window", "compact_at", "idle_compact_after"):
            value = payload.get(name, _UNSET)
            if value is _UNSET:
                continue
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
                raise _refuse(400, "bad_number", field=name)
            # Told here: further in, a number too long to be a float is an error of another kind.
            if value is not None and not (isinstance(value, int) or math.isfinite(value)) or (
                value is not None and abs(value) > _NUMBER_MAX
            ):
                raise _refuse(400, "out_of_range", field=name)
            changes[name] = value
        if not changes:
            raise _refuse(400, "nothing_to_change")
        # The model the page read the settings of: they are not written to another one.
        expected = payload.get("model_id")
        if expected is not None:
            if not isinstance(expected, str) or not expected:
                raise _refuse(400, "bad_name", field="model_id")
            changes["expected_model"] = expected
        host = await get_host()
        try:
            window = await host.set_model_window(**changes)
        except LookupError:
            raise _refuse(409, "no_model") from None
        except RuntimeError as exc:
            if type(exc).__name__ != "ModelChanged":
                raise
            raise _refuse(409, "stale", model=str(exc)) from None
        except ValueError as exc:
            raise _refuse(400, "out_of_range", message=str(exc)) from None
        return {"success": True, "window": window}

    # -- where things are -------------------------------------------------

    @router.get("/places")
    async def get_places() -> dict[str, Any]:
        """Return the directories the host keeps things in, and how much each holds."""
        from nekopower.host.storage import _classify_path_safety

        host = await get_host()
        places = host.places()

        def _safe_targets() -> list[Path | None]:
            targets: list[Path | None] = []
            host_paths = getattr(host, "paths", None)
            host_root = host_paths.root() if host_paths is not None and callable(getattr(host_paths, "root", None)) else None
            for place in places:
                p = Path(place["path"])
                if place["key"] in ("worktrees", "task_agents"):
                    allowed = host_root if host_root is not None else p.parent
                    if _classify_path_safety(p, allowed) != "ok":
                        targets.append(None)
                        continue
                targets.append(p)
            return targets

        def _measure_places() -> list[tuple[int | None, bool]]:
            return _measure(_safe_targets(), _SIZE_BUDGET_SECONDS)

        measured = await asyncio.to_thread(_measure_places)
        return {
            "success": True,
            "places": [
                {**place, "exists": size is not None, "bytes": size, "bytes_whole": whole}
                for place, (size, whole) in zip(places, measured, strict=True)
            ],
        }

    @router.post("/places/open")
    async def open_place(payload: dict[str, Any]) -> dict[str, Any]:
        """Show one of those directories in the system's file manager. Only one of them, by its key."""
        host = await get_host()
        key = (payload or {}).get("key")
        path = next((Path(place["path"]) for place in host.places() if place["key"] == key), None)
        if path is None:
            raise _refuse(400, "bad_place")
        if key in ("worktrees", "task_agents"):
            resolve_open = getattr(host, "resolve_storage_open_path", None)
            if callable(resolve_open):
                try:
                    path = await resolve_open("place", key)
                except FileNotFoundError:
                    raise _refuse(404, "place_missing") from None
                except ValueError:
                    raise _refuse(400, "bad_place") from None
            else:
                from nekopower.host.storage import _classify_path_safety

                safety = await asyncio.to_thread(_classify_path_safety, path, path.parent)
                if safety == "missing":
                    raise _refuse(404, "place_missing")
                if safety != "ok":
                    raise _refuse(400, "bad_place")
        if not await asyncio.to_thread(path.is_dir):
            raise _refuse(404, "place_missing")
        opener = open_directory
        if opener is None:
            from utils.native_directory import open_directory as opener
        try:
            await asyncio.to_thread(opener, path)
        except Exception as exc:  # noqa: BLE001 - NativeDirectoryError, with its own code
            logger.warning("showing a directory failed (exc_type=%s)", type(exc).__name__)
            raise _refuse(500, "open_failed") from None
        return {"success": True}

    # -- disk space management --------------------------------------------

    @router.get("/storage")
    async def get_storage() -> dict[str, Any]:
        """Return the disk space breakdown, cleanable items, and automatic cleanup settings."""
        host = await get_host()
        return {"success": True, **(await host.storage_overview())}

    @router.get("/storage/space")
    async def get_disk_space() -> dict[str, Any]:
        """Return how the disks NekoPower works on stand: the worst level, and those that are low."""
        host = await get_host()
        return {"success": True, **(await host.disk_overview())}

    @router.post("/storage/settings")
    async def set_storage_settings(payload: dict[str, Any]) -> dict[str, Any]:
        """Update automatic cleanup switches and retention days for working folders and worktrees."""
        payload = payload or {}
        given: dict[str, Any] = {}
        for flag_name in ("auto_clean_work_dirs", "auto_clean_worktrees"):
            if flag_name in payload:
                value = payload[flag_name]
                if not isinstance(value, bool):
                    raise _refuse(400, "bad_flag", field=flag_name)
                given[flag_name] = value
        for days_name in ("work_dir_kept_days", "worktree_kept_days"):
            if days_name in payload:
                value = payload[days_name]
                if isinstance(value, bool) or not isinstance(value, int):
                    raise _refuse(400, "bad_number", field=days_name)
                given[days_name] = value
        if not given:
            raise _refuse(400, "nothing_to_change")
        host = await get_host()
        try:
            updated = await host.set_storage_settings(**given)
        except ValueError as exc:
            code = str(exc)
            raise _refuse(400, code if code in ("bad_flag", "out_of_range") else "out_of_range") from None
        except OSError as exc:
            logger.warning("storage settings could not be saved: %s", type(exc).__name__)
            raise _refuse(409, "storage_not_saved") from None
        return {"success": True, "settings": updated}

    @router.post("/storage/work-dirs/clean")
    async def clean_storage_work_dirs(payload: dict[str, Any]) -> dict[str, Any]:
        """Remove selected host-owned working directories, skipping any that are in use."""
        ids = (payload or {}).get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500 or not all(isinstance(x, str) and x for x in ids):
            raise _refuse(400, "bad_ids")
        host = await get_host()
        try:
            result = await host.clean_work_dirs(ids)
        except ValueError as exc:
            code = str(exc)
            raise _refuse(400, code if code in ("bad_ids", "bad_work_dir") else "bad_work_dir") from None
        return {"success": True, **result}

    @router.post("/storage/worktrees/clean")
    async def clean_storage_worktrees(payload: dict[str, Any]) -> dict[str, Any]:
        """Discard selected left-over worktrees, retry previously discarded ones, or remove orphans."""
        ids = (payload or {}).get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500 or not all(isinstance(x, str) and x for x in ids):
            raise _refuse(400, "bad_ids")
        host = await get_host()
        try:
            result = await host.clean_worktrees(ids)
        except ValueError as exc:
            code = str(exc)
            raise _refuse(400, "bad_ids" if code == "bad_ids" else "bad_worktree") from None
        return {"success": True, **result}

    @router.post("/storage/transcripts/clean")
    async def clean_storage_transcripts(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Clean expired session transcripts, inactive tool output caches, or the files that were handed over, right away.

        Of those files (``handed``) only the ones the page told the user of:
        ``upto`` and the ``ids`` are what the overview gave with them.
        """
        from nekopower.host.handed_paths import HandedSeen

        given = payload or {}
        mode, seen = given.get("mode", "expired"), None
        if mode not in ("expired", "outputs", "handed"):
            raise _refuse(400, "bad_mode")
        if mode == "handed":
            upto, ids = given.get("upto"), given.get("ids")
            if type(upto) is not int or upto < 0 or not isinstance(ids, list) or not ids or not all(isinstance(each, str) for each in ids):
                raise _refuse(400, "bad_ids")
            seen = HandedSeen(upto, frozenset(ids))
        host = await get_host()
        result = await host.clean_transcripts(mode, seen)
        return {"success": True, **result}

    @router.post("/storage/open")
    async def open_storage_item(payload: dict[str, Any]) -> dict[str, Any]:
        """Show a validated host directory, working folder, or worktree in the system file manager."""
        payload = payload or {}
        kind = payload.get("kind")
        item_id = payload.get("id")
        if kind not in ("place", "work_dir", "worktree"):
            raise _refuse(400, "bad_kind")
        if not isinstance(item_id, str) or not item_id.strip():
            raise _refuse(400, "bad_name")
        host = await get_host()
        try:
            path = await host.resolve_storage_open_path(kind, item_id)
        except FileNotFoundError:
            raise _refuse(404, "place_missing") from None
        except ValueError as exc:
            code = str(exc)
            if code == "no_worktree":
                raise _refuse(404, code) from None
            known = ("bad_place", "bad_work_dir", "bad_worktree", "bad_kind", "bad_name")
            raise _refuse(400, code if code in known else "bad_name") from None
        opener = open_directory
        if opener is None:
            from utils.native_directory import open_directory as opener
        try:
            await asyncio.to_thread(opener, path)
        except Exception as exc:  # noqa: BLE001 - NativeDirectoryError, with its own code
            logger.warning("showing a storage directory failed (exc_type=%s)", type(exc).__name__)
            raise _refuse(500, "open_failed") from None
        return {"success": True}

    # -- the task agent space ---------------------------------------------
    #
    # ``project`` names a project, none of it the space all projects share;
    # an archived project is named by its directory and ``archive_year``.

    def scope(project: Any, archive_year: Any = None) -> tuple[str | None, str | None]:
        for value in (project, archive_year):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise _refuse(400, "bad_name")
        return project, archive_year

    def _is_stray_scope(project: str | None) -> bool:
        if project is None:
            return False
        from nekopower.host.paths import is_stray_scope

        try:
            return is_stray_scope(project)
        except ValueError:
            raise _refuse(400, "bad_name") from None

    async def there(host: Any, project: str | None, *, allow_stray: bool = False) -> None:
        """Refuse to write for a project (or stray topic when ``allow_stray``) that is not there.

        Writing would make its directory: a project nobody began, which
        then stands in the way of the archived one of its name.
        """
        if project is None:
            return
        if allow_stray and _is_stray_scope(project):
            from nekopower.host.paths import DEFAULT_STRAY_TOPIC, parse_stray_topic

            if parse_stray_topic(project) == DEFAULT_STRAY_TOPIC:
                # Built-in default stray scope (`stray:_general` / legacy `_daily`) can be initialized on demand,
                # including upgraded installs that only had legacy `projects/_daily`.
                return
            if not await space_call(host.space.has_stray_topic(project)):
                raise _refuse(404, "no_project")
            return
        if await space_call(host.space.get_project(project)) is None:
            raise _refuse(404, "no_project")

    async def space_call(work: Awaitable[Any]) -> Any:
        """Await a call into the space; what it refuses is told with a code."""
        from nekopower.host.space import SpaceError

        try:
            return await work
        except SpaceError as exc:
            raise _refuse(400, "space_refused", message=str(exc)) from None
        except ValueError:
            # A name that is no name of a directory (``safe_segment``).
            raise _refuse(400, "bad_name") from None

    def text_of(payload: dict[str, Any], name: str, *, required: bool = False) -> str | None:
        value = payload.get(name)
        if value is None and not required:
            return None
        if not isinstance(value, str) or len(value) > _TEXT_LIMIT:
            raise _refuse(400, "bad_text", field=name)
        return value

    def number_of(payload: dict[str, Any]) -> str:
        """The number a page gave its request (``PageRequests``); "" for none."""
        number = payload.get("request")
        if number is None:
            return ""
        if not isinstance(number, str) or not 8 <= len(number) <= 64:
            raise _refuse(400, "bad_text", field="request")
        return number

    async def once(number: str, do: Callable[..., Awaitable[dict[str, Any]]], commission_id: str | None = None) -> dict[str, Any]:
        """Do what a page asked for, once where it gave that a number, and return the reply. ``do`` is given ``request`` then.

        ``commission_id``: what it is said to; None where it hands work over.
        """
        if not number:
            return await do()
        from nekopower.host.page_requests import CalledOff

        try:
            return await (await get_host()).requests.once(number, lambda: do(request=number), commission_id)
        except CalledOff:
            # The page was told already that it was not taken.
            raise _refuse(409, "not_taken") from None

    @router.post("/requests/{number}/settle")
    async def settle_request(number: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Say what became of a request of which the page never heard back: ``state``.

        ``taken`` with what it was answered with (``commission_id``, ``run``,
        ``stopped``, ...: after a restart the first two alone);
        ``not_taken``, and it will not be, should it come yet; or ``going``:
        to be asked again. ``commission_id``: what was said to that one;
        without it, work that was handed over.
        """
        number = number_of({"request": number})
        said_to = text_of(payload or {}, "commission_id")
        host = await get_host()
        await told_of_here(host, [said_to])
        said = await host.requests.settle(number, said_to)
        await told_of_here(host, [said.get("commission_id")])
        return {"success": True, **said}

    @router.get("/space/projects")
    async def list_projects() -> dict[str, Any]:
        """Return the projects, the archived ones last."""
        host = await get_host()
        projects = await space_call(host.space.list_projects())
        return {"success": True, "projects": [project.to_json() for project in projects]}

    @router.post("/space/projects/pr-delivery")
    async def set_project_pr_delivery(payload: dict[str, Any]) -> dict[str, Any]:
        """Set the delivery target of new worktrees for one project."""
        from nekopower.host.space import ProjectPRDelivery

        project, _ = scope(payload.get("project"))
        if project is None or "delivery" not in payload:
            raise _refuse(400, "bad_pr_delivery")
        try:
            delivery = ProjectPRDelivery.parse(payload["delivery"])
        except ValueError as exc:
            raise _refuse(400, str(exc)) from None
        host = await get_host()
        try:
            changed = await host.space.set_project_pr_delivery(project, delivery)
        except ValueError as exc:
            raise _refuse(400, "pr_delivery_needs_workdir" if str(exc) == "pr_delivery_needs_workdir" else "bad_name") from None
        except OSError:
            raise _refuse(409, "space_refused") from None
        if changed is None:
            raise _refuse(404, "no_project")
        return {"success": True, "project": changed.to_json()}

    @router.get("/space/stray-topics")
    async def list_stray_topics() -> dict[str, Any]:
        """Return active stray lesson topics so the console can inspect, edit, confirm, or delete them."""
        host = await get_host()
        topics = await space_call(host.space.list_stray_topic_details())
        return {"success": True, "topics": topics}

    @router.post("/space/pick-directory")
    async def choose_directory(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Show the system's dialog for choosing a folder, on the computer the application runs on.

        Returns ``path``, or ``cancelled`` when the user closed the dialog.
        Nothing is changed by it: what is chosen is sent back by the page
        with whatever it is for.
        """
        start = (payload or {}).get("start")
        picker = pick_directory
        if picker is None:
            from utils import native_directory

            def picker(start_path: str) -> str | None:
                try:
                    return native_directory.pick_directory(start_path=start_path)
                except native_directory.DirectoryPickerCancelled:
                    return None

        try:
            chosen = await asyncio.to_thread(picker, start if isinstance(start, str) else "")
        except Exception as exc:  # noqa: BLE001 - NativeDirectoryError: no dialog can be shown here
            logger.warning("the dialog for choosing a folder could not be shown (exc_type=%s)", type(exc).__name__)
            raise _refuse(500, "picker_unavailable") from None
        if not chosen:
            return {"success": True, "cancelled": True}
        return {"success": True, "path": str(chosen)}

    @router.post("/space/projects/workdir")
    async def set_project_workdir(payload: dict[str, Any]) -> dict[str, Any]:
        """Change where the task agents of a project work. Nothing is moved; the next commission starts there."""
        payload = payload or {}
        project, _ = scope(payload.get("project"))
        workdir = payload.get("workdir")
        if project is None or not isinstance(workdir, str):
            raise _refuse(400, "bad_name")
        host = await get_host()
        try:
            changed = await host.set_project_workdir(project, workdir)
        except LookupError:
            raise _refuse(404, "no_project") from None
        except ValueError as exc:
            code = str(exc)
            if code not in ("not_absolute", "not_a_directory", "host_directory"):
                # A name that is no name of a directory (``safe_segment``).
                code = "bad_name"
            raise _refuse(400, code) from None
        except RuntimeError as exc:
            if type(exc).__name__ == "HostShuttingDown":
                # Asked for while the service is going down: as if it were not there to answer.
                raise _refuse(503, "agent_unreachable") from None
            if type(exc).__name__ == "ProjectUnreadable":
                # Its record cannot be read: nothing of it was changed.
                raise _refuse(409, "space_refused") from None
            if type(exc).__name__ != "ProjectBusy":
                raise
            raise _refuse(409, "project_busy", reason=str(exc)) from None
        return {"success": True, "project": changed}

    @router.get("/space/rules")
    async def read_rules(project: str | None = None, archive_year: str | None = None) -> dict[str, Any]:
        """Return the rules the user wrote for a project (an archived one by its year), or for every task agent."""
        host = await get_host()
        project, archive_year = scope(project, archive_year)
        return {"success": True, "text": await space_call(host.space.read_rules(project, archive_year=archive_year))}

    @router.put("/space/rules")
    async def write_rules(payload: dict[str, Any]) -> dict[str, Any]:
        """Write the rules as the user gave them."""
        payload = payload or {}
        project, _ = scope(payload.get("project"))
        if payload.get("archive_year") is not None or _is_stray_scope(project):
            # Archived projects are read-only and stray topics do not have per-topic AGENTS.md rules.
            raise _refuse(400, "space_refused")
        text = text_of(payload, "text", required=True)
        host = await get_host()
        await there(host, project)
        await space_call(host.space.write_rules(text, project))
        return {"success": True, "text": await space_call(host.space.read_rules(project))}

    @router.get("/space/index")
    async def read_index(project: str | None = None, archive_year: str | None = None) -> dict[str, Any]:
        """Return the index a task agent is given when it starts; an archived project's by its year."""
        host = await get_host()
        project, archive_year = scope(project, archive_year)
        return {"success": True, "text": await space_call(host.space.read_index(project, archive_year=archive_year))}

    @router.get("/space/entries")
    async def list_entries(project: str | None = None, archive_year: str | None = None) -> dict[str, Any]:
        """Return the entries of a project or of the space, without their text."""
        host = await get_host()
        project, archive_year = scope(project, archive_year)
        entries = await space_call(host.space.list_entries(project, archive_year=archive_year))
        return {"success": True, "entries": [entry.to_json() for entry in entries]}

    @router.post("/space/entries")
    async def file_entry(payload: dict[str, Any]) -> dict[str, Any]:
        """Keep an entry the user wrote."""
        from nekopower.host.space import ENTRY_TYPES

        payload = payload or {}
        project, _ = scope(payload.get("project"))
        title = text_of(payload, "title", required=True)
        content = text_of(payload, "content", required=True)
        kind = payload.get("kind", ENTRY_TYPES[0])
        if kind not in ENTRY_TYPES:
            raise _refuse(400, "bad_kind")
        if not title.strip():
            raise _refuse(400, "bad_text", field="title")
        host = await get_host()
        await there(host, project, allow_stray=True)
        entry, _new = await space_call(host.space.file_entry(
            project, title=title, content=content, kind=kind, description=text_of(payload, "description") or "",
        ))
        return {"success": True, "entry": entry.to_json()}

    @router.post("/space/import-guides")
    async def import_space_guides(payload: dict[str, Any]) -> dict[str, Any]:
        """Import external Markdown reference guides into the task agent space."""
        payload = payload or {}
        project, _ = scope(payload.get("project"))
        raw_path = text_of(payload, "path", required=True)
        if not raw_path.strip():
            raise _refuse(400, "bad_text", field="path")
        host = await get_host()
        await there(host, project, allow_stray=True)
        result = await space_call(
            host.import_space_guides(raw_path.strip(), project=project)
        )
        return {"success": True, **result}

    @router.get("/space/entries/{entry_id}")
    async def read_entry(entry_id: str, project: str | None = None, archive_year: str | None = None) -> dict[str, Any]:
        """Return one entry with its text."""
        host = await get_host()
        project, archive_year = scope(project, archive_year)
        entry = await space_call(host.space.read_entry(entry_id, project, archive_year=archive_year))
        if entry is None:
            raise _refuse(404, "no_entry")
        return {"success": True, "entry": entry.to_json()}

    @router.patch("/space/entries/{entry_id}")
    async def edit_entry(entry_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Change an entry: each of ``title``, ``description``, ``kind``, ``content`` that is given."""
        from nekopower.host.space import ENTRY_TYPES

        payload = payload or {}
        project, archive_year = scope(payload.get("project"), payload.get("archive_year"))
        changes = {name: text_of(payload, name) for name in ("title", "description", "content")}
        changes = {name: value for name, value in changes.items() if value is not None}
        if payload.get("kind") is not None:
            if payload["kind"] not in ENTRY_TYPES:
                raise _refuse(400, "bad_kind")
            changes["kind"] = payload["kind"]
        if not changes:
            raise _refuse(400, "nothing_to_change")
        if "title" in changes and not changes["title"].strip():
            raise _refuse(400, "bad_text", field="title")
        host = await get_host()
        entry = await space_call(host.space.edit_entry(entry_id, project, archive_year=archive_year, **changes))
        if entry is None:
            raise _refuse(404, "no_entry")
        return {"success": True, "entry": entry.to_json()}

    @router.delete("/space/entries/{entry_id}")
    async def delete_entry(entry_id: str, project: str | None = None, archive_year: str | None = None) -> dict[str, Any]:
        """Remove an entry. The same note is not kept again when a task agent files it."""
        host = await get_host()
        project, archive_year = scope(project, archive_year)
        if not await space_call(host.space.delete_entry(entry_id, project, archive_year=archive_year)):
            raise _refuse(404, "no_entry")
        return {"success": True}

    @router.post("/space/entries/{entry_id}/confirm")
    async def confirm_entry(entry_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Promote a pending entry or restore an expired entry back to active."""
        body = payload or {}
        if body.get("archive_year") is not None:
            raise _refuse(400, "space_refused")
        project, _ = scope(body.get("project"))
        host = await get_host()
        entry = await space_call(host.confirm_space_entry(entry_id, project))
        if entry is None:
            raise _refuse(404, "no_entry")
        return {"success": True, "entry": entry}

    @router.get("/space/status")
    async def get_space_status(project: str | None = None) -> dict[str, Any]:
        """Return read-only space consolidation and review status."""
        project, _ = scope(project)
        host = await get_host()
        return {"success": True, "status": await space_call(host.space_status(project))}

    @router.post("/space/tidy")
    async def trigger_space_tidy(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run an immediate consolidation pass on demand."""
        body = payload or {}
        project, _ = scope(body.get("project"))
        host = await get_host()
        result = await space_call(host.tidy_space(project))
        return {"success": True, **result}

    @router.get("/space/removed")
    async def read_removed(project: str | None = None, archive_year: str | None = None) -> dict[str, Any]:
        """Return what is remembered of the entries the user removed, which are not kept again."""
        host = await get_host()
        project, archive_year = scope(project, archive_year)
        notes = await space_call(host.space.read_notes(project, archive_year=archive_year))
        return {"success": True, "removed": notes.get("removed", [])}

    @router.delete("/space/removed")
    async def unremove_note(
        title: str = "", project: str | None = None, archive_year: str | None = None
    ) -> dict[str, Any]:
        """Remove a title from the removed-entry blacklist so future lessons can be filed again."""
        if archive_year is not None and str(archive_year).strip():
            raise _refuse(400, "space_refused")
        clean_title = str(title or "").strip()
        if not clean_title:
            raise _refuse(400, "bad_text", field="title")
        project, _ = scope(project)
        host = await get_host()
        if not await space_call(host.unremove_space_note(clean_title, project)):
            raise _refuse(404, "not_found")
        return {"success": True}

    @router.get("/space/reviews")
    async def list_reviews(project: str | None = None, archive_year: str | None = None, limit: int = 100) -> dict[str, Any]:
        """Return the reviews of a project, or of every project, newest first, without their text.

        Of a project that is named, those of the one that is there now;
        with ``archive_year``, those of the one archived that year. Two
        projects of a name are two projects.
        """
        host = await get_host()
        project, archive_year = scope(project, archive_year)
        wanted = max(1, min(int(limit), 500))
        reviews = await space_call(host.space.list_reviews(project, limit=None if project is not None else wanted))
        if project is not None:
            reviews = [review for review in reviews if review.archive_year == archive_year][:wanted]
        return {"success": True, "reviews": [review.to_json() for review in reviews]}

    @router.get("/space/reviews/{commission_id}")
    async def read_review(commission_id: str) -> dict[str, Any]:
        """Return the review of a commission with its text."""
        host = await get_host()
        review = await space_call(host.space.read_review(commission_id))
        if review is None:
            raise _refuse(404, "no_review")
        return {"success": True, "review": review.to_json()}

    @router.delete("/space/reviews/{commission_id}")
    async def delete_review(commission_id: str) -> dict[str, Any]:
        """Remove the review of a commission."""
        host = await get_host()
        if not await space_call(host.space.delete_review(commission_id)):
            raise _refuse(404, "no_review")
        return {"success": True}

    # -- the task agents at a glance, and making one -----------------------

    @router.get("/board")
    async def get_board(project: str | None = None, known_revision: str | None = None) -> dict[str, Any]:
        """Return the task agents by project, one card each; ``unchanged`` when nothing moved since ``known_revision``."""
        host = await get_host()
        project, _ = scope(project)
        board = await host.board(project, None, known_revision or None, outside=nearby())
        return {"success": True, **board}

    # -- the agency: the sessions, their journals, and what is pushed of them -----
    #
    # docs/design/nekopower-agency/03-session-journal-and-stream.md. Read only, but for the
    # place the user read to and what the user hands a session. No model is asked.

    async def session_or_404(host: Any, session_id: str) -> Any:
        session = await host.ledger.get_session(session_id)
        if session is None:
            # One the user has in another program has a journal as well, once it was read.
            session = await host.outside.records.get(session_id)
        if session is None:
            raise _refuse(404, "no_session")
        return session

    def elsewhere(session: Any) -> bool:
        """Whether the user has a session in another program, also one that is gone on with here."""
        return getattr(session, "kind", "outside") == "outside"

    async def as_written(host: Any, session: Any, read: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        """Read of the journal of a session, with how often that was written anew from its beginning (``epoch``).

        Only that of another program is. A page that has it as it was before
        reads it anew: so what is told is of the ``epoch`` it is told with.
        """

        async def epoch() -> int:
            held = await host.outside.records.get(session.id) if elsewhere(session) else None
            return held.epoch if held is not None else 0

        now = await epoch()
        for _ in range(3):
            before, found = now, await read()
            now = await epoch() if elsewhere(session) else before
            if now == before:
                return {"epoch": before, **found}
        # Written anew each time it was read: which of them this is of cannot be told.
        raise _refuse(503, "journal_changing")

    async def without_elsewhere(host: Any, note: Any) -> Any:
        """What a page on another computer is told of a note: nothing of what the user has in other programs, also of one gone on with here."""
        if note.event == "outside" or (note.event == "ask" and await host.outside.records.those([note.data.get("session")])):
            return None
        if note.event != "sessions":
            return note
        rows = [row for row in note.data["sessions"] if not row.get("outside")]
        return replace(note, data={**note.data, "sessions": rows}) if rows or note.data.get("gone") else None

    @router.get("/sessions")
    async def list_sessions(archived: bool = False, before: int | None = None) -> dict[str, Any]:
        """Return the rows of the sessions at work and in use, or (``archived``) a page of those put away."""
        if before is not None and not 0 < before <= _ROW_MAX:
            raise _refuse(400, "bad_number", field="before")
        host = await get_host()
        found = await host.sessions_listing(archived=archived, before=before)
        if not nearby():
            found = {**found, "sessions": [row for row in found["sessions"] if not row.get("outside")]}
        return {"success": True, **found}

    @router.get("/sessions/{session_id}/journal/outline")
    async def journal_outline(session_id: str) -> dict[str, Any]:
        """Return an outline of every turn of a session's journal, and whatever belongs to no turn, whole."""
        host = await get_host()
        session = await session_or_404(host, session_id)
        return {"success": True, **(await as_written(host, session, lambda: host.journal.outline(session_id)))}

    @router.get("/sessions/{session_id}/journal")
    async def journal_page(
        session_id: str, before: int | None = None, since: int | None = None, limit: int = _JOURNAL_PAGE
    ) -> dict[str, Any]:
        """Return a page of a session's journal: the latest before ``before``; or, with ``since``, what changed after it."""
        for name, value in (("before", before), ("since", since)):
            if value is not None and not 0 <= value <= _ROW_MAX:
                raise _refuse(400, "bad_number", field=name)
        if not 1 <= limit <= _JOURNAL_PAGE_MAX:
            raise _refuse(400, "bad_number", field="limit")
        host = await get_host()
        session = await session_or_404(host, session_id)

        def read() -> Awaitable[dict[str, Any]]:
            if since is not None:
                return host.journal.changes(session_id, since=since, limit=limit)
            return host.journal.page(session_id, before=before, limit=limit)

        return {"success": True, **(await as_written(host, session, read))}

    @router.get("/sessions/{session_id}/journal/content")
    async def journal_content(session_id: str, commission: str, seq: int, field: str, offset: int = 0) -> dict[str, Any]:
        """Return a piece of the whole of a long text of a session's journal, by the row it is of; never by a path."""
        if not 0 <= seq <= _ROW_MAX or not 0 <= offset <= _ROW_MAX:
            raise _refuse(400, "bad_number", field="seq" if not 0 <= seq <= _ROW_MAX else "offset")
        host = await get_host()
        await session_or_404(host, session_id)
        found = await host.journal.content(session_id, commission, seq, field, offset)
        if found is None:
            raise _refuse(404, "no_full_text")
        return {"success": True, **found}

    @router.get("/journal/search")
    async def search_journals(q: str | None = None, session: str | None = None, offset: int = 0) -> dict[str, Any]:
        """Return the sessions in which the words ``q`` were said, the one where that was last first, with where in each.

        In what they were given, told and answered, and in what they
        replied; ``session`` asks for one alone, and for more of its
        places (``offset`` goes on in these). ``whole`` is false while not all that is on record was
        looked through yet: asked again, there may be more.
        """
        if not isinstance(q, str) or not q.split() or len(q) > _QUERY_LIMIT:
            raise _refuse(400, "bad_query")
        if not 0 <= offset <= _ROW_MAX:
            raise _refuse(400, "bad_number", field="offset")
        from nekopower.host.journal.search import SearchUnavailable

        host = await get_host()
        try:
            found = await host.search_journals(q, outside=nearby(), session_id=session or None, offset=offset)
        except SearchUnavailable as exc:
            logger.warning("what was said could not be looked through (reason=%s)", exc)
            raise _refuse(503, "search_unavailable") from None
        return {"success": True, **found}

    @router.post("/sessions/{session_id}/pin")
    async def pin_session(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Have a session stand at the top of the list of them, or (``pinned`` false) no more.

        Answers with its row in that list as it is by then (``session``).
        """
        pinned = (payload or {}).get("pinned")
        if not isinstance(pinned, bool):
            raise _refuse(400, "bad_value", field="pinned")
        taken = await (await get_host()).pin_session(session_id, pinned)
        if taken is None:
            raise _refuse(404, "no_familiar")
        return {"success": True, **taken}

    @router.post("/sessions/{session_id}/read")
    async def read_session(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Put on record how far the user read a session's journal: further than before, or nothing changes."""
        cursor = (payload or {}).get("cursor")
        if isinstance(cursor, bool) or not isinstance(cursor, int) or not 0 <= cursor <= _ROW_MAX:
            raise _refuse(400, "bad_number", field="cursor")
        host = await get_host()
        if not await host.mark_read(session_id, cursor):
            raise _refuse(404, "no_session")
        return {"success": True}

    @router.post("/sessions/{session_id}/commissions")
    async def hand_session_work(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Hand a session that has nothing in hand what the user wrote, as a commission of its own. No model is asked.

        One that is at something is told more instead (``/commissions/{id}/tell``):
        409 ``session_busy``. ``not_taking_work`` for one put away; ``switched_off``
        while NekoPower or its task agents are off; ``no_room`` where a disk it
        would work on is too full (on record as failed); ``too_long`` for more than
        it is given whole (``AGENCY_COMMISSION_TEXT_MAX_TOKENS``; nothing is filed).
        ``run`` is the run that begins with this, for a stop that means this
        one however late the page hears of it. ``again``: the id of the entry the text
        is of, where it is not written anew but said once more ("try again"): what was
        said after it then still comes after it.
        """
        text = text_of(payload or {}, "text", required=True)
        if not text.strip():
            raise _refuse(400, "bad_text", field="text")
        again = text_of(payload, "again") or ""
        if len(again) > 128:
            raise _refuse(400, "bad_text", field="again")
        host = await get_host()

        async def handed(**by: Any) -> dict[str, Any]:
            try:
                commission_id = await host.commission_in_session(session_id, text, character=character, again=again, **by)
            except LookupError:
                raise _refuse(404, "no_session") from None
            except ValueError as exc:
                code = str(exc)
                known = ("session_busy", "not_taking_work", "switched_off", "no_room", "too_long", "no_character")
                raise _refuse(409, code if code in known or code.startswith("outside_") else "not_taken") from None
            return {"success": True, "commission_id": commission_id, "run": await host.run_of(commission_id, first=True)}

        return await once(number_of(payload or {}), handed)

    # -- the sessions the user has in other programs -----------------------------
    #
    # docs/design/nekopower-agency/08-outside-sessions.md. Their journals are read as those of the
    # host's own sessions (above), once ``/open`` read them; what the user says to one goes to
    # ``/sessions/{id}/commissions``, and it is one of the host's own from then on.

    async def outside_call(call: Any) -> Any:
        """Await what is done with a session of another program; its refusal is the answer, with what that program said."""
        from nekopower.outside.types import OutsideRefused

        try:
            return await call
        except LookupError:
            raise _refuse(404, "no_session") from None
        except OutsideRefused as refused:
            raise _refuse(409, f"outside_{refused.code}", message=refused.detail, **refused.more) from None

    @router.get("/outside")
    async def list_outside(
        runtime: list[str] = Query(default=[]), without: list[str] = Query(default=[]), account: str = "",
        project: str | None = None, days: int = 30,
        archived: bool = False, hidden: bool = False, find: str = "", limit: int = 500,
    ) -> dict[str, Any]:
        """Return the sessions of other programs as they are on record; asks the programs anew beside it where it is time to.

        ``days``: changed since then; 0 for all there are. ``runtime``: of
        these kinds only; ``without``: of any but these.
        """
        from nekopower.host.outside_records import PAGE_MAX

        if not 0 <= days <= 36500:
            raise _refuse(400, "bad_number", field="days")
        if not 1 <= limit <= PAGE_MAX:
            raise _refuse(400, "bad_number", field="limit")
        host = await get_host()
        return {"success": True, **(await host.outside.listing(
            days=days or None, runtimes=tuple(runtime), without=tuple(without), account=account, project=project, archived=archived,
            hidden=hidden, find=find[:200], limit=limit,
        ))}

    @router.post("/outside/refresh")
    async def refresh_outside(payload: dict[str, Any]) -> dict[str, Any]:
        """Begin asking every program for its sessions anew. Answers at once: ``GET /outside`` says how it goes."""
        days = (payload or {}).get("days", 30)
        if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= 36500:
            raise _refuse(400, "bad_number", field="days")
        host = await get_host()
        host.outside.refresh(days=days or None)
        return {"success": True}

    @router.post("/outside/share")
    async def share_outside(payload: dict[str, Any]) -> dict[str, Any]:
        """Have all accounts of a kind use one set of sessions, that of the user's own sign-in; or each its own again."""
        payload = payload or {}
        kind, on = text_of(payload, "runtime", required=True), payload.get("on")
        if not isinstance(on, bool):
            raise _refuse(400, "bad_flag", field="on")
        host = await get_host()
        return {"success": True, **(await outside_call(host.outside.share(kind, on)))}

    @router.get("/outside/{outside_id}")
    async def outside_session(outside_id: str) -> dict[str, Any]:
        host = await get_host()
        held = await host.outside.records.get(outside_id)
        if held is None:
            raise _refuse(404, "no_session")
        return {"success": True, "session": held.to_json()}

    @router.post("/outside/{outside_id}/open")
    async def open_outside(outside_id: str) -> dict[str, Any]:
        """Read what is new of a session, and go on doing so for as long as a page shows it."""
        host = await get_host()
        return {"success": True, "session": (await outside_call(host.outside.open(outside_id))).to_json()}

    @router.patch("/outside/{outside_id}")
    async def change_outside(outside_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Rename a session, archive it, or put it out of sight here; one of them. ``there``: whether its own program knows."""
        payload = payload or {}
        host = await get_host()
        if "title" in payload:
            title = " ".join((text_of(payload, "title", required=True) or "").split())
            if not title or len(title) > 200:
                raise _refuse(400, "bad_text", field="title")
            changed, there = await outside_call(host.outside.rename(outside_id, title))
        elif isinstance(payload.get("archived"), bool):
            changed, there = await outside_call(host.outside.archive(outside_id, payload["archived"]))
        elif isinstance(payload.get("hidden"), bool):
            changed, there = await outside_call(host.outside.hide(outside_id, payload["hidden"])), False
        else:
            raise _refuse(400, "bad_flag", field="hidden")
        return {"success": True, "session": changed.to_json(), "there": there}

    @router.delete("/outside/{outside_id}")
    async def delete_outside(outside_id: str) -> dict[str, Any]:
        """Delete a session in its own program, and once it is, here. The page asks the user first."""
        host = await get_host()
        await outside_call(host.outside.delete(outside_id))
        return {"success": True}

    # What was used, and what may still be (``nekopower/host/usage_board.py``). Worked out when a
    # page asks, and only then; None stands for what a kind of task agent does not report.

    async def usage_board() -> Any:
        from nekopower.host.usage_board import UsageBoard

        return UsageBoard(await get_host(), free_quota, outside=nearby())

    @router.get("/sessions/{session_id}/meter")
    async def session_meter(session_id: str) -> dict[str, Any]:
        """Return how full a session's conversation is, how fast it is now, and what it may still use."""
        found = await (await usage_board()).meter(session_id)
        if found is None:
            raise _refuse(404, "no_session")
        return {"success": True, **found}

    @router.get("/sessions/{session_id}/meter/context")
    async def session_meter_context(session_id: str) -> dict[str, Any]:
        """Return what a session's conversation is made of; ``parts`` None where the host does not hold it."""
        found = await (await usage_board()).context_parts(session_id)
        if found is None:
            raise _refuse(404, "no_session")
        return {"success": True, **found}

    @router.get("/usage")
    async def usage_overview(days: int = 7) -> dict[str, Any]:
        """Return what was used in the last ``days`` days, by the hour and by kind of task agent."""
        from nekopower.host.usage_board import DAYS_MAX

        if not 1 <= days <= DAYS_MAX:
            raise _refuse(400, "bad_days")
        return {"success": True, **(await (await usage_board()).overview(days))}

    @router.get("/usage/requests")
    async def usage_requests(
        days: int = 7, before: int | None = None, limit: int = 50, kind: str | None = None, session: str | None = None
    ) -> dict[str, Any]:
        """Return a page of the requests of the last ``days`` days, the newest first: those before the row ``before``."""
        from nekopower.host.usage_board import DAYS_MAX, REQUESTS_PAGE_MAX

        if not 1 <= days <= DAYS_MAX:
            raise _refuse(400, "bad_days")
        if before is not None and not 0 < before <= _ROW_MAX:
            raise _refuse(400, "bad_number", field="before")
        if not 1 <= limit <= REQUESTS_PAGE_MAX:
            raise _refuse(400, "bad_limit")
        board = await usage_board()
        return {"success": True, **(await board.requests(days, before=before, limit=limit, kind=kind, session_id=session))}

    @router.get("/stream")
    async def stream(
        request: Request, session: list[str] = Query(default=[]), after: int | None = None, visible: bool = False
    ) -> StreamingResponse:
        """Push what changes in the journals and the sessions, as server-sent events, for as long as the page is there.

        ``session`` names the sessions whose entries it is told (any number
        up to ``_STREAM_SESSIONS_MAX``); every connection is told of the rows
        of the sessions and of the questions. Told first what came after
        the number it had last: ``Last-Event-ID`` as the browser sends it on
        its own, or else ``after``. ``visible``: its window is on the screen;
        a page connects anew when that changes. A question of work the user
        handed over there is theirs to read first then (``Reporter.question``):
        not on another computer, where nothing can be answered.
        """
        if len(session) > _STREAM_SESSIONS_MAX:
            raise _refuse(400, "too_many_sessions")
        said = (request.headers.get("last-event-id") or "").strip()
        resume: int | None = after
        if said:
            if not said.isascii() or not said.isdigit() or len(said) > 19:
                raise _refuse(400, "bad_number", field="Last-Event-ID")
            resume = int(said)
        if resume is not None and not 0 <= resume <= _ROW_MAX:
            raise _refuse(400, "bad_number", field="after")
        host = await get_host()
        try:
            hub = await host.journal_hub()
        except RuntimeError as exc:
            if type(exc).__name__ == "HostShuttingDown":
                raise _refuse(503, "agent_unreachable") from None
            raise
        # (Before there is a connection: were it to fail after, that would stand for a page for good.)
        if not nearby():
            # Nor is anything read there for such a page.
            theirs = await host.outside.records.those(session)
            session = [each for each in session if each not in theirs]
        await host.outside.looked_at(session)
        listener = await hub.connect(session, resume, visible=visible and nearby())

        async def told() -> Any:
            try:
                yield "retry: 3000\n\n"
                while True:
                    note = await listener.next(_STREAM_BEAT_SECONDS)
                    if await request.is_disconnected():
                        return
                    if note is not None and not nearby():
                        note = await without_elsewhere(host, note)
                        if note is None:
                            continue
                    yield ": still here\n\n" if note is None else note.text()
            finally:
                hub.disconnect(listener)

        return _LettingGo(
            told(),
            on_end=lambda: hub.disconnect(listener),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/templates")
    async def get_templates(project: str | None = None) -> dict[str, Any]:
        """Return what kinds of task agent there are to choose from."""
        host = await get_host()
        project, _ = scope(project)
        return {"success": True, "templates": await host.templates(project)}

    @router.post("/familiars/draft")
    async def draft_familiar(payload: dict[str, Any]) -> dict[str, Any]:
        """Fill in the form of a new task agent from a sentence about it. One call of the summary model; nothing is made."""
        payload = payload or {}
        text = text_of(payload, "text", required=True)
        workdir = payload.get("workdir")
        if workdir is not None and not isinstance(workdir, str):
            raise _refuse(400, "bad_text", field="workdir")
        host = await get_host()
        if workdir:
            # The names of what is in it go to a model: only a directory a task agent could be given.
            try:
                await host.working_directory(workdir)
            except ValueError as exc:
                code = str(exc)
                raise _refuse(
                    400, code if code in ("not_absolute", "not_a_directory", "host_directory") else "bad_name"
                ) from None
        try:
            draft = await host.draft_session(text, workdir or None)
        except RuntimeError as exc:
            if type(exc).__name__ != "DraftError":
                raise
            reason = str(getattr(exc, "reason", "failed"))
            raise _refuse(400 if reason == "empty" else 502, "draft_failed", reason=reason) from None
        return {"success": True, "draft": draft}

    @router.post("/familiars")
    async def make_familiar(payload: dict[str, Any]) -> dict[str, Any]:
        """Make a task agent for something lasting: a new project and its own session. Nothing is started.

        ``runtime`` is the one it is to run in and nowhere else (``GET /console/runtimes``);
        without it, it runs where new work goes. ``account`` is the one of that runtime's it
        works with, for good; without it, the one used last there. ``request``: the number a page
        gave this, to ask by it whom it made where no reply came (``/requests/{number}/settle``).
        """
        payload = payload or {}
        number = number_of(payload)
        fields = {
            name: text_of(payload, name) or ""
            for name in ("name", "preset", "title", "duty", "description", "rules", "runtime", "account")
        }
        workdir = payload.get("workdir")
        if workdir is not None and not isinstance(workdir, str):
            raise _refuse(400, "bad_text", field="workdir")
        character_name = payload.get("lanlan_name")
        if not isinstance(character_name, str) or not character_name.strip():
            character_name = await character() if character is not None else None
        host = await get_host()

        async def make(**_by: Any) -> dict[str, Any]:
            try:
                # With no preset named, one that does the work: a boss only hands work on to the others.
                made = await host.open_session(
                    character_name or "", fields["name"], preset=fields["preset"] or "general", title=fields["title"],
                    duty=fields["duty"], description=fields["description"], workdir=workdir or None, rules=fields["rules"],
                    runtime=fields["runtime"].strip(), account=fields["account"].strip(),
                    account_unasked=payload.get("account_unasked") is True, partners=payload.get("partners"),
                )
            except ValueError as exc:
                from nekopower.host.runtimes import RUNTIME_REFUSALS

                if _is_coded(exc):
                    raise _coded_refusal(exc) from None
                code = str(exc)
                known = (
                    "no_character", "bad_name", "name_taken", "bad_preset", "not_absolute", "not_a_directory", "host_directory",
                    *RUNTIME_REFUSALS,
                )
                raise _refuse(400, code if code in known else "bad_name") from None
            return {"success": True, **made}

        return await once(number, make)

    @router.patch("/familiars/{session_id}/card")
    async def write_card(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Write the title, the duty or the summary of a task agent's card, as the user's own words.

        What the user wrote is not written over by a review or by the task
        agent itself; an empty line empties it and keeps it the user's.
        """
        payload = payload or {}
        lines = {name: text_of(payload, name) for name in ("title", "duty", "summary")}
        lines = {name: value for name, value in lines.items() if value is not None}
        if not lines:
            raise _refuse(400, "nothing_to_change")
        host = await get_host()
        try:
            session, written = await host.ledger.write_card(session_id, by="user", **lines)
        except ValueError as exc:
            if str(exc) != "ended":
                raise
            # Its task agent works in another session by now: its card is that one's.
            raise _refuse(409, "card_ended") from None
        if session is None:
            raise _refuse(404, "no_familiar")
        return {"success": True, "written": list(written)}

    @router.post("/familiars/{session_id}/rename")
    async def rename_familiar(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Rename a familiar (its agent record and current session name)."""
        name = text_of(payload or {}, "name", required=True)
        if not name or not name.strip():
            raise _refuse(400, "bad_name")
        from nekopower.outside.types import OutsideRefused

        host = await get_host()
        try:
            renamed = await host.rename(session_id, name.strip())
        except OutsideRefused as refused:
            raise _refuse(409, f"outside_{refused.code}", message=refused.detail) from None
        except LookupError:
            raise _refuse(404, "no_familiar") from None
        except ValueError as exc:
            code = str(exc)
            if code == "name_taken":
                raise _refuse(409, "name_taken") from None
            raise _refuse(400, code if code in ("bad_name", "not_renameable") else "bad_name") from None
        return {"success": True, **renamed}

    @router.post("/familiars/{session_id}/duty")
    async def change_duty(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Change what kind of task agent a session is (its preset), as the user asks.

        It holds from the task agent's next start; ``at_work`` in the
        answer says a run of it is under way, which goes on as it was.
        """
        preset = text_of(payload or {}, "preset", required=True)
        if not preset.strip():
            raise _refuse(400, "bad_preset")
        host = await get_host()
        try:
            changed = await host.change_duty(session_id, preset.strip())
        except LookupError:
            raise _refuse(404, "no_familiar") from None
        except ValueError as exc:
            code = str(exc)
            if code in ("tree_not_landed", "changed_meanwhile", "ended"):
                # As it stands it cannot be changed; it can once that is seen to, or looked at again.
                raise _refuse(409, code) from None
            raise _refuse(400, code if code in ("not_changeable", "bad_preset") else "bad_preset") from None
        return {"success": True, **changed}

    @router.post("/familiars/{session_id}/dismiss")
    async def dismiss_familiar(session_id: str) -> dict[str, Any]:
        """Dismiss a task agent, as the user asks: it takes no work until it is recalled. Nothing of it is removed."""
        host = await get_host()
        try:
            dismissed = await host.dismiss(session_id)
        except LookupError:
            raise _refuse(404, "no_familiar") from None
        except ValueError as exc:
            code = str(exc)
            if code in ("at_work", "tree_not_landed"):
                # As it stands it cannot be dismissed; it can once that is seen to.
                raise _refuse(409, code) from None
            raise _refuse(400, "not_dismissable") from None
        return {"success": True, **dismissed}

    @router.post("/familiars/{session_id}/merge")
    async def merge_familiar(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Merge a member of a project into another one of it (``into``), as the user asks.

        The one that stays takes over what the other did and what waited
        for it; the other is no task agent of its own from then on.
        """
        into = text_of(payload or {}, "into", required=True)
        if not into.strip():
            raise _refuse(400, "not_mergeable")
        host = await get_host()
        try:
            merged = await host.merge(session_id, into.strip())
        except LookupError:
            raise _refuse(404, "no_familiar") from None
        except ValueError as exc:
            code = str(exc)
            if code in ("at_work", "tree_not_landed", "ended"):
                # As they stand they are not merged; they can be once that is seen to.
                raise _refuse(409, code) from None
            raise _refuse(400, "not_mergeable") from None
        return {"success": True, **merged}

    @router.post("/familiars/{session_id}/recall")
    async def recall_familiar(session_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Recall a shelved task agent, as the user asks: where it was, or into the project that is named."""
        project = text_of(payload or {}, "project")
        if project is not None:
            project, _ = scope(project)
        host = await get_host()
        try:
            recalled = await host.recall(session_id, project.strip() if project else None)
        except LookupError as exc:
            # (The project that is not there is what the error says; the session otherwise.)
            raise _refuse(404, "no_project" if project and str(exc.args[0] if exc.args else "") == project.strip() else "no_familiar") from None
        except ValueError as exc:
            code = str(exc)
            if code in ("project_archived", "too_many_members", "tree_not_landed", "at_work", "leader_there"):
                # (``leader_there``: the project it led has another leader by now.)
                raise _refuse(409, code) from None
            raise _refuse(400, code if code in ("not_recallable", "bad_preset") else "not_recallable") from None
        return {"success": True, **recalled}

    @router.post("/familiars/{session_id}/model")
    async def set_familiar_model(session_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Set which model one task agent is sent to, as the user asks; ``{"slot": null}`` takes that away.

        It holds from the task agent's next start, whatever preset it is
        given later; ``at_work`` in the answer says a run of it is under
        way, which goes on with the model it was opened with.
        """
        slot = (payload or {}).get("slot")
        if slot is not None and (not isinstance(slot, str) or not slot.strip()):
            raise _refuse(400, "bad_value")
        host = await get_host()
        try:
            changed = await host.set_model(session_id, slot.strip() if isinstance(slot, str) else None)
        except LookupError:
            raise _refuse(404, "no_familiar") from None
        except ValueError as exc:
            code = str(exc)
            if code in ("ended", "changed_meanwhile"):
                raise _refuse(409, code) from None
            if code in ("not_settable", "bad_value", "no_slots"):
                raise _refuse(400, code) from None
            # Why the slot will not do, as the settings of the presets say it (``/role-models``).
            raise _refuse(400, code if code.replace("_", "").isalnum() else "bad_value") from None
        return {"success": True, **changed}

    @router.get("/familiars/{session_id}/resume")
    async def get_resume(session_id: str, before: int | None = None, limit: int | None = None) -> dict[str, Any]:
        """Return what a task agent has done so far: its commissions, the projects they were of, what became of it."""
        if (before is not None and before < 1) or (limit is not None and limit < 1):
            raise _refuse(400, "bad_page")
        host = await get_host()
        found = await host.resume(session_id, limit=limit, before=before)
        if found is None:
            raise _refuse(404, "no_familiar")
        return {"success": True, **found}

    @router.get("/library")
    async def get_library(
        project: str | None = None, loose: bool = False, offset: int = 0, limit: int | None = None
    ) -> dict[str, Any]:
        """Return the shelved task agents: of one project, those that belong to none (``loose``), or all."""
        project, _ = scope(project)
        if offset < 0 or (limit is not None and limit < 1):
            raise _refuse(400, "bad_page")
        host = await get_host()
        return {"success": True, **(await host.library(project, None, loose=loose, limit=limit, offset=offset, outside=nearby()))}

    @router.post("/space/projects/description")
    async def describe_project(payload: dict[str, Any]) -> dict[str, Any]:
        """Write what a project is for, as the user's own words."""
        payload = payload or {}
        project, _ = scope(payload.get("project"))
        description = text_of(payload, "description", required=True)
        if project is None or not description.strip():
            raise _refuse(400, "bad_text", field="description")
        host = await get_host()
        changed = await space_call(host.space.describe_project(project, description, by="user"))
        if changed is None:
            raise _refuse(404, "no_project")
        return {"success": True, "project": changed.to_json()}

    # -- talking to a task agent ------------------------------------------
    #
    # By the commission it has in hand (``commission.id`` on its card).

    @router.post("/commissions/{commission_id}/tell")
    async def tell_commission(commission_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Pass a sentence of the user's on to a task agent that is at work.

        ``question_id``, where the page sends it, is the question the user saw
        as they said it (null for none): a sentence said while the task agent
        waits on another one is not taken (409 ``not_taken``), rather than
        taken for the answer to that. Without it, as it always was.
        """
        payload = payload or {}
        text = text_of(payload, "text", required=True)
        if not text.strip():
            raise _refuse(400, "bad_text", field="text")
        seen: dict[str, Any] = {}
        if "question_id" in payload:
            if payload["question_id"] is not None and not isinstance(payload["question_id"], str):
                raise _refuse(400, "bad_text", field="question_id")
            seen["seen_question"] = payload["question_id"]
        host = await get_host()

        async def told(**by: Any) -> dict[str, Any]:
            if not await host.tell(commission_id, text, **seen, **by):
                # It is over, or not one a task agent works on: nothing took the sentence.
                raise _refuse(409, "not_taken")
            return {"success": True}

        return await once(number_of(payload), told, commission_id)

    @router.post("/commissions/{commission_id}/use-builtin")
    async def give_commission_to_builtin(commission_id: str) -> dict[str, Any]:
        """Have the built-in runtime take a commission that could not start in the one it was asked to run in.

        For one whose detail has ``stuck_on_runtime``. It starts anew with
        what it was given, and its session stays with the built-in runtime.
        """
        host = await get_host()
        try:
            taken = await host.give_to_builtin(commission_id)
        except LookupError:
            raise _refuse(404, "no_commission") from None
        if not taken:
            # Not stuck on that, or taken up meanwhile.
            raise _refuse(409, "not_taken")
        return {"success": True}

    @router.post("/commissions/{commission_id}/redirect")
    async def redirect_commission(commission_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Soft-interrupt a working task agent and redirect it in the same hot session (LOOP-16)."""
        body = payload or {}
        text = text_of(body, "text", required=True)
        if not text.strip():
            raise _refuse(400, "bad_text", field="text")
        spare = body.get("spare_background_jobs")
        if spare is not None and not isinstance(spare, bool):
            raise _refuse(400, "bad_option", field="spare_background_jobs")
        host = await get_host()

        async def redirected(**by: Any) -> dict[str, Any]:
            if not await host.redirect(
                commission_id, text, spare_background_jobs=True if spare is None else spare, **by
            ):
                raise _refuse(409, "not_taken")
            return {"success": True}

        return await once(number_of(body), redirected, commission_id)

    @router.post("/commissions/{commission_id}/ask_ephemeral")
    async def ask_ephemeral_commission(commission_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Run a zero-tool, non-persisted one-shot side-question on an active session (LOOP-19/20)."""
        body = payload or {}
        question = text_of(body, "question", required=True)
        if not question.strip():
            raise _refuse(400, "bad_text", field="question")
        parsed_timeout = parse_finite_float(body.get("timeout"), "timeout")
        timeout = 30.0 if parsed_timeout is None else max(1.0, min(60.0, parsed_timeout))
        host = await get_host()
        try:
            answer = await host.ask_ephemeral(commission_id, question, timeout=timeout)
        except LookupError:
            raise _refuse(409, "not_active") from None
        except ValueError:
            raise _refuse(400, "bad_text", field="question") from None
        except RuntimeError as exc:
            if type(exc).__name__ == "HostShuttingDown":
                raise _refuse(503, "agent_unreachable") from None
            raise _refuse(409, "unsupported", message=str(exc)) from None
        return {"success": True, **answer}

    @router.post("/sessions/{session_id}/side_ask")
    async def side_ask_session(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Answer a read-only side question against a live, idle, or archived session."""
        body = payload or {}
        question = text_of(body, "question", required=True)
        if not question.strip():
            raise _refuse(400, "bad_text", field="question")
        raw_allow_tools = body.get("allow_tools")
        if raw_allow_tools is None:
            allow_tools = False
        elif isinstance(raw_allow_tools, bool):
            allow_tools = raw_allow_tools
        else:
            raise _refuse(400, "bad_flag", field="allow_tools")
        parsed_timeout = parse_finite_float(body.get("timeout"), "timeout")
        timeout = 45.0 if parsed_timeout is None else max(1.0, min(90.0, parsed_timeout))
        raw_turns = body.get("max_turns")
        max_turns = 4
        if raw_turns is not None:
            if isinstance(raw_turns, bool) or not isinstance(raw_turns, int) or raw_turns < 1:
                raise _refuse(400, "bad_number", field="max_turns")
            max_turns = min(raw_turns, 6)
        host = await get_host()
        try:
            answer = await host.side_ask(
                session_id,
                question,
                allow_tools=allow_tools,
                timeout=timeout,
                max_turns=max_turns,
            )
        except LookupError:
            raise _refuse(404, "not_found") from None
        except ValueError:
            raise _refuse(400, "bad_text", field="question") from None
        except RuntimeError as exc:
            if type(exc).__name__ == "HostShuttingDown":
                raise _refuse(503, "agent_unreachable") from None
            raise _refuse(409, "unsupported", message=str(exc)) from None
        return {"success": True, **answer}

    @router.post("/commissions/{commission_id}/answer")
    async def answer_commission(commission_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Give the user's answer to a task agent that waits for one: ``choice`` for a question with options, else ``text``.

        ``selected`` is which options of the questions it put with
        ``ask_user_question`` were picked with a button: for each question,
        by where it stands among them ("0", "1", ...), the labels. A plugin's
        request for confirmation takes ``choice`` "yes" or "no". ``note`` is a sentence the user added to an
        answer that is a choice (an approval, a refusal), which takes no
        words: once the answer is in it is passed on to the task agent as
        ``/tell`` would, and ``note_taken`` says whether it was (None where
        that took longer than this waits for it: it is still being passed
        on).
        """
        payload = payload or {}

        async def answered(request: str = "") -> dict[str, Any]:
            # (Known by its number as long as the host runs: what it asked goes with that.)
            return await take_answer(commission_id, payload)

        return await once(number_of(payload), answered, commission_id)

    async def take_answer(commission_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """``answer_commission``, but for the number of the request."""
        text = text_of(payload, "text") or ""
        note = (text_of(payload, "note") or "").strip()
        then_stop = payload.get("then_stop")
        if then_stop is not None and not isinstance(then_stop, bool):
            raise _refuse(400, "bad_option", field="then_stop")
        choice, question_id = payload.get("choice"), payload.get("question_id")
        for value in (choice, question_id):
            if value is not None and not isinstance(value, str):
                raise _refuse(400, "bad_text", field="choice")
        selected = payload.get("selected")
        if selected is not None and not (
            isinstance(selected, dict)
            and len(selected) <= _SELECTED_LIMIT
            and all(
                isinstance(labels, list)
                and len(labels) <= _SELECTED_LIMIT
                and all(isinstance(label, str) and len(label) <= _TEXT_LIMIT for label in labels)
                for labels in selected.values()
            )
        ):
            raise _refuse(400, "bad_text", field="selected")
        host = await get_host()
        from nekopower.host.governance import (
            ApprovalValidationConflictError,
            approval_id_from_task_id,
            is_approval_task_id,
        )

        if is_approval_task_id(commission_id):
            if not text.strip() and not choice:
                raise _refuse(400, "bad_text", field="text")
            q_id = approval_id_from_task_id(commission_id)
            if not q_id or (question_id is not None and question_id != q_id):
                raise _refuse(409, "not_taken")
            governance = getattr(host, "governance", None)
            if governance is None:
                raise _refuse(409, "not_taken")
            effective_note = (note or (text if choice else "")).strip()
            if len(effective_note) > 300:
                raise _refuse(400, "bad_text", field="note")
            try:
                resolved = await governance.resolve_approval_desktop(
                    q_id,
                    choice or text,
                    note=effective_note,
                    raise_on_validation_conflict=True,
                )
            except ValueError:
                raise _refuse(400, "bad_text", field="choice") from None
            except ApprovalValidationConflictError as exc:
                raise _refuse(409, "approval_conflict", reason=exc.reason) from None
            if resolved is None:
                raise _refuse(409, "not_taken")
            response: dict[str, Any] = {"success": True, "approval": resolved}
            if note:
                response["note_taken"] = True
            return response
        if not text.strip() and not choice:
            # Nothing said: what was picked is the answer, where something was, and only to
            # questions that offer something to pick. Any other question would be handed nothing.
            if not any(label.strip() for labels in (selected or {}).values() for label in labels):
                raise _refuse(400, "bad_text", field="text")
            commission = await host.ledger.get(commission_id)
            asked = commission.question() if commission is not None else None
            # Only of the question that is answered: one that is over, or replaced by another
            # meanwhile, is turned away below as an answer that came too late (409), which the
            # pages say so of.
            if asked and question_id in (None, asked.get("id")):
                if asked.get("kind") != "questions":
                    raise _refuse(400, "bad_text", field="text")
                # Nor what names nothing this question offers, where it offers it: the task
                # agent would be handed an answer with nothing picked and nothing said.
                from nekopower.host.task_agents import build_answers

                picked = build_answers(asked.get("questions") or [], "", selected)["answers"]
                if not any(answer["selected"] for answer in picked):
                    raise _refuse(400, "bad_text", field="selected")
        if then_stop:

            async def answered_then_stopped() -> dict[str, Any] | None:
                run = await host.run_of(commission_id)
                if not await host.answer(commission_id, text, choice=choice, question_id=question_id, selected=selected):
                    return None
                # The run that asked is the one stopped, and none that began since its question was answered.
                return await stop_and_say(host, commission_id, all_told=True, run=run)

            # Both, or the answer alone where it is not taken: as a task of its own, kept referenced, so
            # that a page that goes away between the two (the request cancelled) leaves no answer in
            # without the stop that was to follow it.
            doing = asyncio.ensure_future(answered_then_stopped())
            _notes_on_their_way.add(doing)
            doing.add_done_callback(_stop_after_answer_done)
            stopped = await asyncio.shield(doing)
            if stopped is None:
                raise _refuse(409, "not_taken")
            # What goes wrong after the answer is no failure of the request: the answer is in, and the
            # page is told that the work was not stopped, to be stopped once more.
            reply: dict[str, Any] = {"success": True, "stopped": stopped["stopped"]}
            if not stopped["stopped"]:
                # How it stands: it may have come to its end by itself, with the answer. And, with a code, which of
                # two it is: what worked on it is still to be closed (``stop_unclosed``), or the run that asked is
                # over and another began (``not_taken``), which is not the one to stop.
                reply.update(stopped)
            if note:
                # Nobody is there to be told it any more.
                reply["note_taken"] = False
            return reply
        if not await host.answer(commission_id, text, choice=choice, question_id=question_id, selected=selected):
            # It asked nothing, or what it asked was answered or withdrawn meanwhile.
            raise _refuse(409, "not_taken")
        if not note:
            return {"success": True}
        # The answer is in whatever becomes of this: a note nothing took is said, and is no error.
        # Neither is one that could not be passed on: sent again, the answer would be turned away.
        passing = asyncio.ensure_future(host.tell(commission_id, note))
        # Kept referenced from here on, with its failure put in the log when it is done: also where
        # this request is cancelled while it waits (the page went away), or stops waiting below.
        _notes_on_their_way.add(passing)
        passing.add_done_callback(_note_passed_on)
        # Waited for, and not awaited: the passing on goes on when this stops waiting (it
        # writes the ledger), a request that is itself cancelled is cancelled whatever became of
        # the sentence, and how the passing on ended is read off it, not off what ended the wait.
        done, _ = await asyncio.wait({passing}, timeout=_NOTE_WAIT_SECONDS)
        taken: bool | None
        if not done:
            # Still on its way: not known yet, and not said to be lost.
            taken = None
        elif passing.cancelled() or passing.exception() is not None:
            # The answer was taken; only the sentence was not (logged as it ended). Also where
            # the passing on was cancelled, the host being shut down: anything but saying so
            # would have the answer given again.
            taken = False
        else:
            taken = bool(passing.result())
        return {"success": True, "note_taken": taken}

    @router.get("/questions")
    async def list_questions() -> dict[str, Any]:
        """Return what commissions ask the user right now, the oldest first, each as a card shows it.

        For a page that shows the questions as cards and was not there when
        they were put (it opened later, or its connection was away). A task
        agent's own task agent is among them: the user is asked for it too.
        """
        from nekopower.host.reports import page_question

        host = await get_host()
        waiting = await host.ledger.select(statuses=("waiting_user",), oldest_first=True)
        questions: list[dict[str, Any]] = [
            {
                "task_id": commission.id,
                "title": commission.title,
                "lanlan_name": commission.lanlan_name,
                "route": commission.route,
                "question": page_question(commission.question(), commission.lang or "en"),
            }
            for commission in waiting
            if commission.question()
        ]
        questions = await of_here(host, questions)
        governance = getattr(host, "governance", None)
        governance_unavailable = False
        if governance is not None and callable(getattr(governance, "list_pending_question_rows", None)):
            try:
                questions.extend(await governance.list_pending_question_rows())
            except Exception:  # noqa: BLE001 - isolate governance read failures from regular commission questions
                logger.warning("reading pending governance approval cards failed", exc_info=True)
                governance_unavailable = True
        body: dict[str, Any] = {
            "success": True,
            "questions": questions,
        }
        if governance_unavailable:
            body["governance_unavailable"] = True
        return body

    async def stop_and_say(
        host: Any, commission_id: str, *, all_told: bool, run: int | None = None,
        since: tuple[int, frozenset[str]] | None = None,
    ) -> dict[str, Any]:
        """Stop a commission's work; say how it stands, and whether it was stopped and what worked on it told to close.

        ``stopped`` true: it is down as stopped and closing what worked on it
        raised nothing; with ``all_told`` (asked by a caller that says which
        run it means, as the agency does), the plugin server took the cancel of
        every run of it as well. Without, one it did not take is passed over,
        as it always was. A runtime in a process of its own is told to close,
        not waited for: that it is gone is not what this says.

        Raises ``LookupError`` for one not on record. Where closing what
        worked on it fails, it is down as stopped all the same (written
        first): ``stopped`` false, ``code`` ``stop_unclosed``, and stopping
        it once more closes what is left. Where ``run`` is given and is not
        its run any more as the stop is written, nothing is stopped:
        ``stopped`` false, ``code`` ``not_taken``. The same with ``since``,
        what the user knew of it as they took it back (``Ledger.transition``'s
        ``unless_told_since``), where it was told more than that: ``code``
        ``told_since``.
        """
        from nekopower.host.task_brain import NotThisRun, ToldMoreSince

        try:
            # With ``all_told``, also where the plugin server did not take the cancel of a run of it: not stopped, then.
            more = {} if since is None else {"unless_told_since": since}
            stopped = await host.abort(commission_id, reason="stopped", all_told=all_told, run=run, **more)
        except asyncio.CancelledError:
            raise
        except NotThisRun:
            code = "not_taken"
        except ToldMoreSince:
            code = "told_since"
        except Exception:  # noqa: BLE001 - told as not stopped; stopped once more, what is left is closed
            logger.warning("stopping a commission did not close all that worked on it", exc_info=True)
            code = "stop_unclosed"
        else:
            if stopped is None:
                raise LookupError(commission_id)
            return {"status": stopped.status, "stopped": stopped.status == "cancelled"}
        stands = await host.ledger.get(commission_id)
        if stands is None:
            raise LookupError(commission_id)
        return {"status": stands.status, "stopped": False, "code": code}

    @router.post("/commissions/{commission_id}/stop")
    async def stop_commission(commission_id: str, payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        """Stop what a task agent is doing, as the user asks.

        ``run``, where the page sends it, is the run of the commission it
        meant to stop (``commission.run`` of a session's row): one that ended
        and was taken up again since is not stopped (409 ``not_taken``), up
        to where the stop is written (``Ledger.transition``'s ``only_run``).
        Without it, as it always was. Where what worked on it could not be
        closed it is down as stopped all the same, and this fails as it did
        (500), with the code ``stop_unclosed`` and how it stands: stopped
        once more, what is left is closed. With ``run``, a cancel of a run of
        it the plugin server did not take fails so too; without, it is passed
        over as before.
        """
        run = (payload or {}).get("run")
        if run is not None and (isinstance(run, bool) or not isinstance(run, int)):
            raise _refuse(400, "bad_number", field="run")
        return await stop_it(commission_id, run)

    async def stop_it(commission_id: str, run: int | None, since: tuple[int, frozenset[str]] | None = None) -> dict[str, Any]:
        """``stop_commission``; ``since``: as for ``stop_and_say``."""
        host = await get_host()
        try:
            said = await stop_and_say(host, commission_id, all_told=run is not None, run=run, since=since)
        except LookupError:
            raise _refuse(404, "no_commission") from None
        if said.get("code") in ("not_taken", "told_since"):
            raise _refuse(409, said["code"])
        if not said["stopped"] and said.get("code"):
            raise HTTPException(500, {"code": said["code"], "status": said["status"]})
        return {"success": True, **said}

    @router.post("/commissions/{commission_id}/take-back")
    async def take_back(commission_id: str, payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        """Take back what the user said to a task agent, so that they have it to say again.

        With ``entry``, one sentence of theirs that the task agent has not heard
        yet (the id of its entry in the journal): 409 ``begun`` once it may
        have it, and ``kept`` where it does not have it and is told it all the
        same (no moment to take it back, or its runtime said nothing in time).
        Without, all of the commission: it is stopped,
        with ``run`` and refused as by ``/stop``; and of one that never began
        its journal shows nothing any more. The page may come to ask for that
        later, and with the user having told it more meanwhile, from another
        window: then it goes on (409 ``told_since``). It says for that what it
        had as they took it back: ``seen``, the last row of the journal (0 for
        none), and ``own``, the numbers of what they had said from it by then
        and it did not have yet. Rows are numbered here: no clock is asked.
        """
        payload = payload or {}
        run, entry, seen, own = (payload.get(name) for name in ("run", "entry", "seen", "own"))
        if run is not None and (isinstance(run, bool) or not isinstance(run, int)):
            raise _refuse(400, "bad_number", field="run")
        if seen is not None and (isinstance(seen, bool) or not isinstance(seen, int) or not 0 <= seen <= _ROW_MAX):
            raise _refuse(400, "bad_number", field="seen")
        if own is not None and (not isinstance(own, list) or len(own) > _OWN_LIMIT or not all(isinstance(each, str) for each in own)):
            raise _refuse(400, "bad_text", field="own")
        host = await get_host()
        if entry is not None:
            whose, _, seq = entry.rpartition(":") if isinstance(entry, str) else ("", "", "")
            if whose != commission_id or not (seq.isascii() and seq.isdigit() and len(seq) <= 18):
                raise _refuse(400, "bad_text", field="entry")
            if not await host.take_back(commission_id, int(seq)):
                raise _refuse(409, "kept" if int(seq) in await host.ledger.unheard(commission_id) else "begun")
            return {"success": True}
        said = await stop_it(commission_id, run, None if seen is None else (seen, frozenset(own or ())))
        if said["stopped"]:
            await host.was_taken_back(commission_id)
        return said

    @router.post("/space/projects/archive")
    async def archive_project(payload: dict[str, Any]) -> dict[str, Any]:
        """Put a project away into the archive. Nothing is removed, and a commission that names it brings it back."""
        payload = payload or {}
        project, _ = scope(payload.get("project"))
        if project is None:
            raise _refuse(400, "bad_name")
        host = await get_host()
        try:
            archived = await space_call(host.archive_project(project))
        except LookupError:
            raise _refuse(404, "no_project") from None
        except RuntimeError as exc:
            kind = type(exc).__name__
            if kind == "HostShuttingDown":
                raise _refuse(503, "agent_unreachable") from None
            if kind == "ProjectUnreadable":
                raise _refuse(409, "space_refused") from None
            if kind == "ProjectNotMoved":
                # A file in its directory is held open: it stays where it is.
                raise _refuse(409, "archive_failed") from None
            if kind != "ProjectBusy":
                raise
            raise _refuse(409, "project_busy", reason=str(exc)) from None
        return {"success": True, "project": archived}

    # -- more task agents for a project that is there --------------------------

    async def whose(payload: dict[str, Any]) -> str:
        """Return the character a task agent is for: the one the page names, else the one the user is with now."""
        character_name = payload.get("lanlan_name")
        if isinstance(character_name, str) and character_name.strip():
            return character_name
        return (await character() if character is not None else None) or ""

    @router.post("/familiars/member")
    async def add_member(payload: dict[str, Any]) -> dict[str, Any]:
        """Add a task agent to a project that is there: a member that does work of it. Nothing is started.

        Whether it works in the project's directory or in a git worktree of
        its own is the host's to tell (``seat`` in the answer). ``runtime``
        and ``account`` are as for a new familiar.
        """
        payload = payload or {}
        project, _ = scope(payload.get("project"))
        if project is None:
            raise _refuse(400, "bad_name")
        fields = {name: text_of(payload, name) or "" for name in ("preset", "title", "duty", "runtime", "account")}
        host = await get_host()
        try:
            made = await host.open_member(
                await whose(payload), project, preset=fields["preset"] or "general",
                title=fields["title"], duty=fields["duty"],
                runtime=fields["runtime"].strip(), account=fields["account"].strip(),
            )
        except LookupError:
            raise _refuse(404, "no_project") from None
        except ValueError as exc:
            from nekopower.host.runtimes import RUNTIME_REFUSALS

            if _is_coded(exc):
                raise _coded_refusal(exc) from None
            code = str(exc)
            if code == "too_many_members":
                # The project has as many members that take work as it may (``PROJECT_MEMBERS_MAX``).
                raise _refuse(409, code) from None
            raise _refuse(400, code if code in ("no_character", "bad_preset", *RUNTIME_REFUSALS) else "bad_name") from None
        return {"success": True, **made}

    @router.get("/familiars/{session_id}/partners")
    async def get_partners(session_id: str) -> dict[str, Any]:
        """Return which other kinds of agents a familiar may ask in for a part of its work."""
        host = await get_host()
        try:
            return {"success": True, **await host.partners_of(session_id)}
        except LookupError:
            raise _refuse(404, "no_session") from None

    @router.put("/familiars/{session_id}/partners")
    async def put_partners(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Register them, all at once: ``partners``, each a ``runtime`` and a ``note`` on what it is good for."""
        if "partners" not in (payload or {}):
            # As with the limits: a payload that names none asks for nothing, and takes none away.
            raise _refuse(400, "bad_text", field="partners")
        host = await get_host()
        try:
            return {"success": True, **await host.set_partners(session_id, payload["partners"])}
        except LookupError:
            raise _refuse(404, "no_session") from None
        except ValueError as exc:
            raise _coded_refusal(exc) from None

    @router.patch("/familiars/{session_id}/partners")
    async def change_partners(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Change some of them and leave the others: ``changes``, each a ``runtime`` and what it ``does``.

        ``add`` with a ``note``, ``note`` for another note of one that is
        there still, or ``remove``. With ``note``, ``was`` may list the notes
        it may take the place of: where another stands there by now, that stays.
        """
        host = await get_host()
        try:
            return {"success": True, **await host.change_partners(session_id, (payload or {}).get("changes"))}
        except LookupError:
            raise _refuse(404, "no_session") from None
        except ValueError as exc:
            raise _coded_refusal(exc) from None

    @router.post("/space/projects/leader")
    async def give_leader(payload: dict[str, Any]) -> dict[str, Any]:
        """Give a project a leader, which hands its work out to the others; ``made`` False when it had one."""
        payload = payload or {}
        project, _ = scope(payload.get("project"))
        if project is None:
            raise _refuse(400, "bad_name")
        host = await get_host()
        try:
            made = await host.derive_leader(project, await whose(payload))
        except LookupError:
            raise _refuse(404, "no_project") from None
        except ValueError as exc:
            raise _refuse(400, "no_character" if str(exc) == "no_character" else "bad_name") from None
        return {"success": True, **made}

    # -- the git worktrees task agents work in, and landing what they changed --
    #
    # A worktree is named by its ``id``; see ``NekoPowerHost.worktrees``.

    def tree_refused(exc: Exception) -> HTTPException:
        if isinstance(exc, LookupError):
            return _refuse(404, "no_worktree")
        code = str(exc)
        # ``at_work``: its commission is under way; ``busy``: another decision on it is carried
        # out; ``gone``: its directory, or the repository of its project, is not there any more (it
        # can be discarded); ``not_opened``: it is there and git could not open it just now (try
        # again in a while); ``moved``: one the user sees to was made from where the project worked
        # before (it moved, or was put away), and is not merged there.
        return _refuse(
            409, code if code in (
                "at_work", "busy", "gone", "not_opened", "moved",
                "pr_confirmation_required", "pr_begun", "pr_update_confirmation_required", "pr_repair_unavailable",
                "pr_update_closed", "pr_update_merged", "pr_review_feedback_unavailable",
            ) else "worktree_refused",
        )

    @router.get("/worktrees")
    async def list_worktrees(project: str | None = None) -> dict[str, Any]:
        """Return the git worktrees task agents work in or left for the user, of one project or of all, the oldest first."""
        project, _ = scope(project)
        host = await get_host()
        return {"success": True, "worktrees": await host.worktrees(project)}

    @router.post("/worktrees/{tree_id}/land")
    async def land_worktree(tree_id: str, payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        """Land what a worktree holds: working files by default, or onto a branch / pull request when requested.

        ``instead_of_pr`` (with working files): merged although its task agent asked for a pull request.
        """
        landing: Any = None
        instead_of_pr = False
        if payload:
            strategy = payload.get("strategy", "working_files")
            if strategy in (None, "", "working_files"):
                landing = None
                instead_of_pr = payload.get("instead_of_pr", False)
                if not isinstance(instead_of_pr, bool):
                    raise _refuse(400, "bad_landing")
            elif strategy == "branch":
                from nekopower.host.worktrees import BranchCommit

                branch = payload.get("branch", "")
                message = payload.get("message", "")
                remote = payload.get("remote")
                base_branch = payload.get("base_branch")
                if (
                    not isinstance(branch, str)
                    or not isinstance(message, str)
                    or (remote is not None and not isinstance(remote, str))
                    or (base_branch is not None and not isinstance(base_branch, str))
                ):
                    raise _refuse(400, "bad_landing")
                landing = BranchCommit(branch=branch, message=message, remote=remote, base_branch=base_branch)
            elif strategy == "update_pr":
                from nekopower.host.worktrees import UpdatePullRequest

                landing = UpdatePullRequest()
            elif strategy == "pr":
                from nekopower.host.worktrees import PullRequest

                title = payload.get("title", "")
                body = payload.get("body", "")
                branch = payload.get("branch", "")
                base_branch = payload.get("base_branch")
                remote = payload.get("remote", "origin")
                draft = payload.get("draft", True)
                commit_message = payload.get("commit_message", "")
                if (
                    not isinstance(title, str)
                    or not title.strip()
                    or not isinstance(body, str)
                    or not isinstance(branch, str)
                    or (base_branch is not None and not isinstance(base_branch, str))
                    or not isinstance(remote, str)
                    or not isinstance(draft, bool)
                    or not isinstance(commit_message, str)
                ):
                    raise _refuse(400, "bad_landing")
                landing = PullRequest(
                    title=title,
                    body=body,
                    branch=branch,
                    base_branch=base_branch,
                    remote=remote,
                    draft=draft,
                    commit_message=commit_message,
                )
            else:
                raise _refuse(400, "bad_landing")
        host = await get_host()
        try:
            more = {"landing": landing} if landing is not None else {"instead_of_pr": True} if instead_of_pr else {}
            landed = await host.land_worktree(tree_id, **more)
        except (LookupError, ValueError) as exc:
            raise tree_refused(exc) from None
        return {"success": True, **landed}

    @router.post("/worktrees/{tree_id}/auto-repair-pr")
    async def set_worktree_pr_auto_repair(
        tree_id: str, payload: dict[str, Any] | None = Body(default=None),
    ) -> dict[str, Any]:
        """Set whether GitHub can resume a familiar in this worktree."""
        enabled = (payload or {}).get("enabled")
        if not isinstance(enabled, bool):
            raise _refuse(400, "bad_pr_auto_repair")
        host = await get_host()
        try:
            await host.set_worktree_pr_auto_repair(tree_id, enabled)
        except (LookupError, ValueError) as exc:
            raise tree_refused(exc) from None
        return {"success": True}

    @router.post("/worktrees/{tree_id}/repair-pr")
    async def repair_worktree_pr(tree_id: str) -> dict[str, Any]:
        """Resume its existing task in the same worktree for failing checks or review feedback."""
        host = await get_host()
        try:
            await host.repair_worktree_pr(tree_id)
        except (LookupError, ValueError) as exc:
            raise tree_refused(exc) from None
        return {"success": True}

    @router.post("/worktrees/{tree_id}/resolve-conflict")
    async def resolve_worktree_conflict(
        tree_id: str, payload: dict[str, Any] | None = Body(default=None)
    ) -> dict[str, Any]:
        """Explicitly settle a non-text or structural conflict in a working copy by choosing ``worktree`` or ``project``."""
        from nekopower.host.worktrees import WorktreeError

        if not isinstance(payload, dict):
            raise _refuse(400, "bad_resolution")
        path = payload.get("path")
        choose = payload.get("choose")
        if not isinstance(path, str) or not path.strip() or choose not in ("worktree", "project"):
            raise _refuse(400, "bad_resolution")
        host = await get_host()
        try:
            resolved = await host.resolve_worktree_conflict(tree_id, path, choose=choose)
        except (LookupError, ValueError) as exc:
            if isinstance(exc, ValueError) and str(exc) == "bad_resolution":
                raise _refuse(400, "bad_resolution") from None
            raise tree_refused(exc) from None
        except WorktreeError as exc:
            raise _refuse(409, "conflict_resolution_failed", detail=str(exc)) from None
        return {"success": True, **resolved}

    @router.post("/worktrees/{tree_id}/discard")
    async def discard_worktree(tree_id: str) -> dict[str, Any]:
        """Remove a worktree with what it holds; ``removed`` False when its directory is removed when the host next starts."""
        host = await get_host()
        try:
            removed = await host.discard_worktree(tree_id)
        except (LookupError, ValueError) as exc:
            raise tree_refused(exc) from None
        return {"success": True, **removed}

    @router.post("/worktrees/{tree_id}/keep")
    async def keep_worktree(tree_id: str) -> dict[str, Any]:
        """Leave a worktree to the user, who sees to it personally: nothing reminds of it any more."""
        host = await get_host()
        try:
            kept = await host.keep_worktree(tree_id)
        except (LookupError, ValueError) as exc:
            raise tree_refused(exc) from None
        return {"success": True, "worktree": kept}

    @router.post("/worktrees/{tree_id}/open")
    async def open_worktree(tree_id: str) -> dict[str, Any]:
        """Show the project's directory within a worktree in the system's file manager. Only one the host keeps."""
        host = await get_host()
        found = next((tree for tree in await host.worktrees() if tree.get("id") == tree_id), None)
        if found is None:
            raise _refuse(404, "no_worktree")
        path = Path(str(found.get("workdir") or found.get("path") or ""))
        if not str(path) or not await asyncio.to_thread(path.is_dir):
            raise _refuse(404, "place_missing")
        opener = open_directory
        if opener is None:
            from utils.native_directory import open_directory as opener
        try:
            await asyncio.to_thread(opener, path)
        except Exception as exc:  # noqa: BLE001 - NativeDirectoryError, with its own code
            logger.warning("showing a worktree failed (exc_type=%s)", type(exc).__name__)
            raise _refuse(500, "open_failed") from None
        return {"success": True}

    @router.get("/landing")
    async def get_landing() -> dict[str, Any]:
        """Return the landing settings: ``mode`` (``auto`` / ``ask``), ``inspect``, and ``beside`` where the host has it."""
        host = await get_host()
        return {"success": True, **(await host.landing_settings())}

    @router.post("/landing")
    async def set_landing(payload: dict[str, Any]) -> dict[str, Any]:
        """Set what is given of ``mode``, ``inspect`` and ``beside``; returns the settings as they stand.

        ``beside``: what becomes of work that waits for a member busy with
        something else, in a project without a leader (``ask``, ``open``,
        ``queue``; see ``NekoPowerHost.set_landing_settings``).
        """
        payload = payload or {}
        # Only what is given is passed on: what is left out stays as it is.
        given = {name: payload[name] for name in ("mode", "inspect", "beside") if name in payload}
        if not given:
            raise _refuse(400, "nothing_to_change")
        if "mode" in given and given["mode"] not in ("auto", "ask"):
            raise _refuse(400, "bad_mode")
        if "inspect" in given and not isinstance(given["inspect"], bool):
            raise _refuse(400, "bad_flag")
        if "beside" in given and given["beside"] not in _BESIDE_CHOICES:
            raise _refuse(400, "bad_beside")
        host = await get_host()
        try:
            changed = await host.set_landing_settings(**given)
        except ValueError as exc:
            code = {"bad_inspect": "bad_flag", "bad_beside": "bad_beside"}.get(str(exc), "bad_mode")
            raise _refuse(400, code) from None
        except OSError:
            # Its file could not be written: the settings are what they were.
            raise _refuse(409, "landing_not_saved") from None
        return {"success": True, **changed}

    # -- what happened among the task agents, and who waits for whom -------

    def whole_number(value: Any, code: str, *, least: int = 0) -> int | None:
        """Return a number a page sent as a query; None for none. What is no such number is refused with ``code``."""
        if value is None or value == "":
            return None
        try:
            number = int(str(value), 10)
        except ValueError:
            raise _refuse(400, code) from None
        if not least <= number <= _ROW_MAX:
            raise _refuse(400, code)
        return number

    @router.get("/timeline")
    async def get_timeline(
        project: str | None = None, after: str | None = None, limit: str | None = None
    ) -> dict[str, Any]:
        """Return a page of what happened among the task agents, in the order it happened; see ``NekoPowerHost.timeline``."""
        project, _ = scope(project)
        rows = whole_number(limit, "bad_limit", least=1)
        host = await get_host()
        try:
            page = await host.timeline(project, None, after or None, rows)
        except ValueError:
            # Not a cursor a page of the timeline gave.
            raise _refuse(400, "bad_cursor") from None
        return {"success": True, **page, "entries": await of_here(host, page["entries"])}

    @router.get("/timeline/start")
    async def get_timeline_start() -> dict[str, Any]:
        """Return where a page begins reading the timeline for what happened lately; see ``NekoPowerHost.timeline_start``."""
        host = await get_host()
        begun = await host.timeline_start()
        return {"success": True, **begun, "scene": await of_here(host, begun["scene"])}

    @router.get("/waits")
    async def get_waits(project: str | None = None) -> dict[str, Any]:
        """Return who waits for whom now; see ``NekoPowerHost.waits``."""
        project, _ = scope(project)
        host = await get_host()
        found = await host.waits(project, None)
        return {"success": True, **found, "waits": await of_here(host, found["waits"])}

    # -- the model each kind of task agent is sent to ------------------------

    @router.get("/role-models")
    async def get_role_models(project: str | None = None) -> dict[str, Any]:
        """Return the model setting of every preset (globally or for ``project``), what it comes to, and selectable slots."""
        project, _ = scope(project)
        host = await get_host()
        view = await (host.role_models(project) if project is not None else host.role_models())
        return {"success": True, **view}

    @router.post("/role-models")
    async def set_role_model(payload: dict[str, Any]) -> dict[str, Any]:
        """Set the model the new task agents of one preset are sent to; ``value`` None goes back to its default."""
        payload = payload or {}
        preset, value = payload.get("preset"), payload.get("value")
        project, _ = scope(payload.get("project"))
        host = await get_host()
        await there(host, project)
        try:
            view = await (
                host.set_role_model(preset, value, project=project)
                if project is not None
                else host.set_role_model(preset, value)
            )
        except ValueError as exc:
            code = str(exc)
            known = (
                "unknown_preset", "cannot_inherit", "bad_value", "no_slots", "slot_not_found",
                "model_config_unreadable", "capability_missing",
            )
            raise _refuse(400, code if code in known else "bad_value") from None
        except OSError:
            # The file of settings is there and cannot be read: nothing was written over it.
            raise _refuse(409, "role_models_unreadable") from None
        return {"success": True, **view}

    @router.get("/colony/layout")
    async def get_colony_layout() -> dict[str, Any]:
        """Return persisted colony map node coordinates."""
        host = await get_host()
        positions = await host.get_colony_layout()
        return {"success": True, "positions": positions}

    @router.put("/colony/layout")
    async def save_colony_layout(payload: dict[str, Any]) -> dict[str, Any]:
        """Persist colony map node coordinates (full replace, or delta merge when ``merge`` is true)."""
        body = payload or {}
        positions = body.get("positions")
        if not isinstance(positions, dict):
            raise _refuse(400, "bad_layout")
        merge = body.get("merge", False)
        if not isinstance(merge, bool):
            raise _refuse(400, "bad_flag", field="merge")
        host = await get_host()
        try:
            saved = await (host.patch_colony_layout(positions) if merge else host.set_colony_layout(positions))
        except OSError:
            raise _refuse(409, "layout_not_saved") from None
        return {"success": True, "positions": saved}

    # -- one task agent: what was said in it, what it used ---------------------

    @router.get("/familiars/{session_id}/transcript")
    async def get_transcript(
        session_id: str, before: str | None = None, limit: str | None = None, at: str | None = None
    ) -> dict[str, Any]:
        """Return a page of what was said in a task agent's session, the last entries first asked for.

        ``before`` is the place a page before gave; ``at`` asks for the one
        entry that begins there, whole. A session another runtime holds, or
        one with no record, answers ``readable`` false with the reason.
        """
        place = whole_number(before, "bad_place")
        rows = whole_number(limit, "bad_limit", least=1)
        one = whole_number(at, "bad_place")
        host = await get_host()
        try:
            page = await host.transcript(session_id, place, rows, one)
        except ValueError as exc:
            code = str(exc)
            if code == "record_unreadable":
                raise _refuse(409, code) from None
            raise _refuse(413 if code == "too_large" else 400, code if code in ("bad_place", "too_large") else "bad_place") from None
        if page is None:
            raise _refuse(404, "no_familiar")
        return {"success": True, **page}

    @router.get("/familiars/{session_id}/transcript/search")
    async def search_transcript(session_id: str, q: str | None = None) -> dict[str, Any]:
        """Return where the words ``q`` occur in what was said in a task agent's session, the latest first.

        Each hit is opened whole with ``transcript?at=``. If there is no local
        record the reason matches the transcript page.
        """
        if not isinstance(q, str) or not q.split() or len(q) > _QUERY_LIMIT:
            raise _refuse(400, "bad_query")
        host = await get_host()
        try:
            found = await host.search_transcript(session_id, q)
        except ValueError as exc:
            code = str(exc)
            raise _refuse(409 if code == "record_unreadable" else 400, code if code == "record_unreadable" else "bad_query") from None
        if found is None:
            raise _refuse(404, "no_familiar")
        return {"success": True, **found}

    @router.get("/familiars/{session_id}/team-tasks")
    async def get_team_tasks(session_id: str, known_revision: str | None = None) -> dict[str, Any]:
        """Return the task list a project's leader shares with its team, as it stands now; see ``NekoPowerHost.team_tasks``.

        Read from the leader's ``tasks.json``; no task agent is asked. A
        list that is not there or cannot be read comes back empty. With
        ``known_revision``, ``{"revision", "unchanged": True}`` while the list
        is as that revision had it.
        """
        host = await get_host()
        found = await host.team_tasks(session_id, known_revision or None)
        if found is None:
            raise _refuse(404, "no_familiar")
        return {"success": True, **found}

    @router.get("/familiars/{session_id}/pull-request")
    async def get_familiar_pull_request(session_id: str) -> dict[str, Any]:
        """Read the status of the last GitHub pull request delivered by this familiar."""
        host = await get_host()
        return {"success": True, "pull_request": await host.latest_worktree_pull_request(session_id)}

    @router.get("/familiars/{session_id}/usage")
    async def get_session_usage(session_id: str) -> dict[str, Any]:
        """Return what a task agent used over all it did, and what the commission it has in hand may."""
        host = await get_host()
        usage = await host.session_usage(session_id)
        if usage is None:
            raise _refuse(404, "no_familiar")
        return {"success": True, **usage}

    @router.get("/sessions/{session_id}/context")
    async def get_session_context(session_id: str) -> dict[str, Any]:
        """Return a 6-part context token diagnostic breakdown for ``session_id`` (LOOP-26)."""
        host = await get_host()
        breakdown = await host.session_context(session_id)
        if breakdown is None:
            raise _refuse(404, "no_session")
        return {"success": True, "context": breakdown}

    # -- the commissions ----------------------------------------------------

    @router.get("/commissions")
    async def list_commissions(
        status: str | None = None, project: str | None = None, loose: str | None = None,
        days: str | None = None, limit: str | None = None,
    ) -> dict[str, Any]:
        """Return the commissions, the newest first: those under way and those that changed lately.

        ``status`` is one status or several with commas between them;
        ``project`` keeps to one project, ``loose`` (``1`` or ``true``) to
        those of no project, and the two are not asked for together;
        ``days`` how far back (0: however long ago).
        """
        from nekopower.host.ledger import STATUSES

        wanted = None
        if status:
            wanted = tuple(part.strip() for part in status.split(",") if part.strip())
            if not wanted or any(part not in (*STATUSES, "resting") for part in wanted):
                raise _refuse(400, "bad_status")
        project, _ = scope(project)
        loosely = (loose or "").strip().lower()
        if loosely not in ("", "0", "false", "1", "true"):
            raise _refuse(400, "bad_name")
        if loosely in ("1", "true"):
            if project is not None:
                # Of one project and of none at once: no commission is both.
                raise _refuse(400, "bad_name")
            project = ""
        span = whole_number(days, "bad_days")
        rows = whole_number(limit, "bad_limit", least=1)
        host = await get_host()
        return {"success": True, **(await host.commissions(wanted, project, span, rows, outside=nearby()))}

    @router.get("/commissions/{commission_id}/usage")
    async def get_commission_usage(commission_id: str) -> dict[str, Any]:
        """Return what a commission used and what it may; see ``NekoPowerHost.usage``."""
        host = await get_host()
        usage = await host.usage(commission_id)
        if usage is None:
            raise _refuse(404, "no_commission")
        return {"success": True, **usage}

    @router.get("/commissions/{commission_id}")
    async def get_commission_detail(commission_id: str) -> dict[str, Any]:
        """Return full detail for one commission including archived full_result."""
        host = await get_host()
        detail = await host.commission_detail(commission_id)
        if detail is None:
            raise _refuse(404, "no_commission")
        return {"success": True, **detail}

    @router.get("/commissions/{commission_id}/events")
    async def get_commission_events(
        commission_id: str,
        after: str | None = None,
        limit: str | None = None,
    ) -> dict[str, Any]:
        """Return paginated execution events directly from ``Ledger.events``."""
        cursor = whole_number(after, "bad_after")
        page_limit = whole_number(limit, "bad_limit", least=1)
        host = await get_host()
        data = await host.commission_events(
            commission_id,
            after=0 if cursor is None else cursor,
            limit=page_limit,
        )
        if data is None:
            raise _refuse(404, "no_commission")
        return {"success": True, **data}

    @router.get("/commissions/{commission_id}/diff")
    async def get_commission_diff(
        commission_id: str,
        file: str | None = None,
    ) -> dict[str, Any]:
        """Return landed diff file summary or one file's unified patch."""
        host = await get_host()
        try:
            data = await host.commission_diff(commission_id, file=file)
        except ValueError as exc:
            raise _refuse(400, str(exc) or "bad_path") from None
        except LookupError as exc:
            raise _refuse(404, str(exc) or "no_diff_file") from None
        if data is None:
            raise _refuse(404, "no_commission")
        return {"success": True, **data}

    @router.get("/commissions/{commission_id}/plan")
    async def get_commission_plan(commission_id: str) -> dict[str, Any]:
        """Return persisted plan copy or active waiting_user plan text."""
        host = await get_host()
        data = await host.commission_plan(commission_id)
        if data is None:
            raise _refuse(404, "no_commission")
        return {"success": True, **data}

    def check_artifact_id(artifact_id: str) -> None:
        if (
            not artifact_id
            or artifact_id in (".", "..")
            or len(artifact_id) > 128
            or any(not (ch.isascii() and (ch.isalnum() or ch in "._-")) for ch in artifact_id)
        ):
            raise _refuse(400, "bad_artifact_id")

    @router.get("/commissions/{commission_id}/artifacts")
    async def get_commission_artifacts(commission_id: str) -> dict[str, Any]:
        """Return validated media artifact metadata list for one commission."""
        host = await get_host()
        data = await host.commission_artifacts(commission_id)
        if data is None:
            raise _refuse(404, "no_commission")
        return {"success": True, **data}

    @router.get("/commissions/{commission_id}/artifacts/{artifact_id}/content")
    async def get_commission_artifact_content(commission_id: str, artifact_id: str) -> Response:
        """Stream one validated raster image or PDF artifact with strict nosniff headers."""
        from nekopower.host.handed_files import PDF_MIME
        from nekopower.host.media_artifacts import SUPPORTED_MEDIA_MIMES

        check_artifact_id(artifact_id)
        host = await get_host()
        found = await host.commission_artifact_content(commission_id, artifact_id)
        if found is None:
            raise _refuse(404, "no_artifact")
        data, mime, filename = found
        if mime not in SUPPORTED_MEDIA_MIMES and mime != PDF_MIME:
            raise _refuse(415, "unsupported_media_type")
        disposition = _format_inline_content_disposition(filename)
        return Response(
            content=data,
            media_type=mime,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "private, max-age=300",
                "Content-Disposition": disposition,
            },
        )

    @router.get("/commissions/{commission_id}/artifacts/{artifact_id}/view")
    async def get_commission_artifact_view(commission_id: str, artifact_id: str) -> dict[str, Any]:
        """Return what a page shows of a file that was handed over, as data: never the file, nor markup."""
        check_artifact_id(artifact_id)
        host = await get_host()
        view = await host.commission_artifact_view(commission_id, artifact_id)
        if view is None:
            raise _refuse(404, "no_artifact")
        return {"success": True, **view}

    @router.post("/commissions/{commission_id}/artifacts/{artifact_id}/open-folder")
    async def open_commission_artifact_folder(commission_id: str, artifact_id: str) -> dict[str, Any]:
        """Show the directory something that was handed over lies in, in the system's file manager."""
        check_artifact_id(artifact_id)
        host = await get_host()
        path = await host.commission_artifact_folder(commission_id, artifact_id)
        if path is None:
            raise _refuse(404, "place_missing")
        opener = open_directory
        if opener is None:
            from utils.native_directory import open_directory as opener
        try:
            await asyncio.to_thread(opener, path)
        except Exception as exc:  # noqa: BLE001 - NativeDirectoryError, with its own code
            logger.warning("showing the directory of a file failed (exc_type=%s)", type(exc).__name__)
            raise _refuse(500, "open_failed") from None
        return {"success": True}

    # -- the MCP tools, and how each server is set -----------------------------

    @router.get("/mcp")
    async def get_mcp() -> dict[str, Any]:
        """Return the MCP tools by server, with the setting of each server; see ``NekoPowerHost.mcp_tools``."""
        host = await get_host()
        # Read first: the version is of the settings as they were read for it.
        view = await host.mcp_tools()
        return {"success": True, "version": host.permission_store.version, **view}

    @router.post("/mcp/permission")
    async def set_mcp_permission(payload: dict[str, Any]) -> dict[str, Any]:
        """Set how one MCP server is treated, or all of them when ``server`` is not given.

        A server set to ``auto`` is left without a setting of its own and
        goes by the one all servers share, as one that was never set does
        (``PermissionStore.clear_mcp_server``).
        """
        from nekopower.host.permissions import MCP_SERVER_CATEGORY, MODES, PermissionFileError

        payload = payload or {}
        server, mode = payload.get("server"), payload.get("mode")
        if server is not None and (
            not isinstance(server, str) or not server.strip() or server.strip() == "*" or len(server) > 200
        ):
            raise _refuse(400, "bad_server")
        if mode not in MODES:
            raise _refuse(400, "bad_mode")
        expected = payload.get("expected_version")
        if expected is not None and (isinstance(expected, bool) or not isinstance(expected, int)):
            raise _refuse(400, "bad_version")
        host = await get_host()
        try:
            if server is not None and mode == "auto":
                changed = await host.permission_store.clear_mcp_server(server.strip(), expected_version=expected)
            else:
                changed = await host.permission_store.set_mode(
                    MCP_SERVER_CATEGORY, mode, server.strip() if server is not None else None, expected_version=expected
                )
        except PermissionFileError:
            raise _refuse(409, "permissions_unreadable") from None
        except OSError:
            # The file could not be written.
            raise _refuse(409, "permissions_not_saved") from None
        if not changed:
            raise _refuse(409, "stale")
        view = await host.mcp_tools()
        return {"success": True, "version": host.permission_store.version, **view}

    # -- how much one commission may use ---------------------------------------

    @router.get("/usage-limit")
    async def get_usage_limit() -> dict[str, Any]:
        """Return how much the work on one commission may use before the user is asked."""
        host = await get_host()
        return {"success": True, **(await host.usage_limit())}

    @router.post("/usage-limit")
    async def set_usage_limit(payload: dict[str, Any]) -> dict[str, Any]:
        """Set that limit, in tokens; ``tokens`` None goes back to the default."""
        payload = payload or {}
        # Said in so many words: a payload that names no ``tokens`` asks for nothing, and does
        # not put the limit back to the default.
        if "tokens" not in payload:
            raise _refuse(400, "not_a_number", field="tokens")
        tokens = payload["tokens"]
        if tokens is not None and (isinstance(tokens, bool) or not isinstance(tokens, int)):
            raise _refuse(400, "not_a_number", field="tokens")
        host = await get_host()
        try:
            view = await host.set_usage_limit(tokens)
        except ValueError:
            raise _refuse(400, "out_of_range", field="tokens") from None
        except OSError:
            # Its file could not be written: the limit is what it was.
            raise _refuse(409, "limit_not_saved") from None
        return {"success": True, **view}

    @router.get("/work-limit")
    async def get_work_limit() -> dict[str, Any]:
        """Return how long one commission may work and how many messages it may be sent where no tokens are reported."""
        host = await get_host()
        return {"success": True, **(await host.work_limits())}

    @router.post("/work-limit")
    async def set_work_limit(payload: dict[str, Any]) -> dict[str, Any]:
        """Set ``seconds``, ``messages`` or both; None goes back to the default. Holds for commissions that begin after it."""
        changes = {name: payload[name] for name in ("seconds", "messages") if name in (payload or {})}
        # As above: a payload that names neither asks for nothing.
        if not changes:
            raise _refuse(400, "not_a_number", field="seconds")
        for name, value in changes.items():
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise _refuse(400, "not_a_number", field=name)
        from nekopower.host.work_limit import settable

        out = next((name for name, value in changes.items() if value is not None and not settable(name, value)), None)
        if out is not None:
            raise _refuse(400, "out_of_range", field=out)
        host = await get_host()
        try:
            view = await host.set_work_limits(changes)
        except OSError:
            # Its file could not be written: the limits are what they were.
            raise _refuse(409, "limit_not_saved") from None
        return {"success": True, **view}

    # -- how she likes tasks done -----------------------------------------

    def preference_json(preference: Any) -> dict[str, Any]:
        return {
            "id": preference.id, "kind": preference.kind, "text": preference.text, "origin": preference.origin,
            "observations": preference.observations, "active": preference.active,
            "lanlan_name": preference.lanlan_name, "updated_at": preference.updated_at,
        }

    @router.get("/preferences")
    async def list_preferences() -> dict[str, Any]:
        """Return what was kept of how the user wants tasks done."""
        host = await get_host()
        return {"success": True, "preferences": [preference_json(item) for item in await host.preferences.list()]}

    @router.patch("/preferences/{preference_id}")
    async def edit_preference(preference_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Change a preference: its ``text``, and whether it is ``active``."""
        payload = payload or {}
        text = text_of(payload, "text")
        active = payload.get("active")
        if active is not None and not isinstance(active, bool):
            raise _refuse(400, "bad_flag")
        if text is None and active is None:
            raise _refuse(400, "nothing_to_change")
        if text is not None and not text.strip():
            raise _refuse(400, "bad_text", field="text")
        if not 0 < preference_id <= _ROW_MAX:
            raise _refuse(404, "no_preference")
        host = await get_host()
        preference = await host.preferences.get(preference_id)
        if preference is None:
            raise _refuse(404, "no_preference")
        if text is not None:
            preference = await host.preferences.edit(preference_id, text=text)
        if active is not None and preference is not None:
            preference = await host.preferences.set_active(preference_id, active)
        if preference is None:
            raise _refuse(404, "no_preference")
        return {"success": True, "preference": preference_json(preference)}

    @router.delete("/preferences/{preference_id}")
    async def remove_preference(preference_id: int) -> dict[str, Any]:
        """Forget a preference."""
        if not 0 < preference_id <= _ROW_MAX:
            raise _refuse(404, "no_preference")
        host = await get_host()
        if not await host.preferences.remove(preference_id):
            raise _refuse(404, "no_preference")
        return {"success": True}

    # -- built-in periodic cron jobs --------------------------------------

    @router.get("/cron/jobs")
    async def list_cron_jobs(lanlan_name: str | None = None, enabled_only: bool = False) -> dict[str, Any]:
        """Return persisted built-in cron jobs."""
        host = await get_host()
        jobs = await host.list_cron_jobs(lanlan_name=lanlan_name or None, enabled_only=bool(enabled_only))
        return {"success": True, "jobs": [job.to_json() for job in jobs]}

    @router.post("/cron/jobs")
    async def create_cron_job(payload: dict[str, Any]) -> dict[str, Any]:
        """Create and schedule a new built-in periodic or one-shot cron job."""
        from nekopower.host.cron import CronExpressionError

        body = payload or {}
        name = text_of(body, "name", required=True)
        schedule = text_of(body, "schedule", required=True)
        prompt = text_of(body, "prompt", required=True)
        recurring = body.get("recurring", True)
        if not isinstance(recurring, bool):
            raise _refuse(400, "bad_flag", field="recurring")
        enabled = body.get("enabled", True)
        if not isinstance(enabled, bool):
            raise _refuse(400, "bad_flag", field="enabled")
        catch_up = body.get("catch_up", True)
        if not isinstance(catch_up, bool):
            raise _refuse(400, "bad_flag", field="catch_up")
        no_expiry = body.get("no_expiry", False)
        if not isinstance(no_expiry, bool):
            raise _refuse(400, "bad_flag", field="no_expiry")
        if "delivery" not in body or body["delivery"] is None:
            delivery = "passive"
        else:
            raw_delivery = body["delivery"]
            if not isinstance(raw_delivery, str):
                raise _refuse(400, "bad_delivery")
            delivery = raw_delivery.strip()
        project_raw = body.get("project")
        project = scope(project_raw)[0] if project_raw is not None else None
        session_id = text_of(body, "session_id")
        character_name = body.get("lanlan_name")
        if not isinstance(character_name, str) or not character_name.strip():
            character_name = (await character() if character is not None else None) or ""
        expires_at = parse_finite_float(body.get("expires_at"), "expires_at")
        jitter_seconds = parse_finite_float(body.get("jitter_seconds"), "jitter_seconds")

        host = await get_host()
        try:
            job = await host.create_cron_job(
                name=name,
                schedule=schedule,
                prompt=prompt,
                lanlan_name=character_name,
                recurring=recurring,
                project=project,
                session_id=session_id or None,
                delivery=delivery,
                enabled=enabled,
                expires_at=expires_at,
                no_expiry=no_expiry,
                catch_up=catch_up,
                jitter_seconds=jitter_seconds,
            )
        except CronExpressionError as exc:
            raise _refuse(400, "bad_schedule", message=str(exc)) from None
        except ValueError as exc:
            code = str(exc)
            if code == "too_many_jobs":
                raise _refuse(409, "too_many_jobs") from None
            raise _refuse(
                400,
                code
                if code in ("bad_name", "bad_prompt", "bad_delivery", "expires_before_next_run", "session_project_mismatch")
                else "bad_cron_job",
            ) from None
        return {"success": True, "job": job.to_json()}

    @router.patch("/cron/jobs/{job_id}")
    async def update_cron_job(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Update an existing built-in cron job."""
        from nekopower.host.cron import CronExpressionError

        body = payload or {}
        changes: dict[str, Any] = {}
        for str_field in ("name", "schedule", "prompt", "delivery", "session_id"):
            if str_field in body:
                val = text_of(body, str_field)
                if val is None and str_field != "session_id":
                    raise _refuse(400, "bad_text", field=str_field)
                changes[str_field] = val
        if "project" in body:
            changes["project"] = scope(body["project"])[0] if body["project"] is not None else None
        for bool_field in ("recurring", "enabled", "catch_up"):
            if bool_field in body:
                if not isinstance(body[bool_field], bool):
                    raise _refuse(400, "bad_flag", field=bool_field)
                changes[bool_field] = body[bool_field]
        for num_field in ("expires_at", "jitter_seconds"):
            if num_field in body:
                changes[num_field] = parse_finite_float(body[num_field], num_field)
        if "no_expiry" in body:
            if not isinstance(body["no_expiry"], bool):
                raise _refuse(400, "bad_flag", field="no_expiry")
            if "expires_at" not in body:
                changes["no_expiry"] = body["no_expiry"]
        if not changes:
            raise _refuse(400, "nothing_to_change")
        host = await get_host()
        try:
            job = await host.update_cron_job(job_id, **changes)
        except CronExpressionError as exc:
            raise _refuse(400, "bad_schedule", message=str(exc)) from None
        except ValueError as exc:
            code = str(exc)
            raise _refuse(
                400,
                code if code in ("bad_name", "bad_prompt", "bad_delivery", "session_project_mismatch") else "bad_cron_job",
            ) from None
        if job is None:
            raise _refuse(404, "no_cron_job")
        return {"success": True, "job": job.to_json()}

    @router.delete("/cron/jobs/{job_id}")
    async def delete_cron_job(job_id: str) -> dict[str, Any]:
        """Delete a built-in cron job."""
        host = await get_host()
        if not await host.delete_cron_job(job_id):
            raise _refuse(404, "no_cron_job")
        return {"success": True}

    @router.post("/cron/jobs/{job_id}/run")
    async def run_cron_job_now(job_id: str) -> dict[str, Any]:
        """Trigger a built-in cron job immediately."""
        host = await get_host()
        result = await host.run_cron_job_now(job_id)
        if result is None:
            raise _refuse(404, "no_cron_job")
        return {"success": True, **result}

    from .api_messenger import register_messenger_console_routes

    register_messenger_console_routes(router, get_host, character=character, refuse=_refuse)

    return router
