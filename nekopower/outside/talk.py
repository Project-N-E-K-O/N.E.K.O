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

"""How a kind's own program is started and asked about its sessions.

Three ways, by what a program has: a conversation over its standard input
and output (``AcpTalk`` for ACP, ``RpcTalk`` for a protocol of its own), a
service on this computer it is started as (``HttpTalk``), and a command that
is over at once (``Talks.run``). ``Talks`` starts what is not up yet, keeps
it for a while after it was last used, and ends it.

Nothing is asked of a model here. A program that asks for something itself
(whether it may do a thing) is refused: it is only being read. What goes on
a command line is written by a way, and never what another program or the
user said; an id is checked before it does (``checked_id``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from nekopower.acp.connection import INTERNAL_ERROR, METHOD_NOT_FOUND, AcpClosed, AcpConnection, AcpError, _wait, kill_tree
from nekopower.outside.types import OutsideRefused, Place
from utils.asyncio_executor import to_thread_through_cancellation

logger = logging.getLogger(__name__)

# How long a program may take to be ready, to answer, and to go on its own once it is no longer needed, in seconds.
READY_SECONDS = 60.0
REQUEST_SECONDS = 60.0
CLOSE_SECONDS = 3.0
# How long one stays up after it was last asked something.
KEPT_SECONDS = 45.0
# The most a command may say: a session of a year of work is some tens of megabytes.
OUTPUT_MAX_BYTES = 256 * 1024 * 1024
AUTH_REQUIRED = -32000
_RESOURCE_NOT_FOUND = -32002
_INVALID_PARAMS = -32602
_CREATE_NO_WINDOW = 0x08000000
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
_SECRET = re.compile(r"[A-Za-z0-9_+=-]{20,}")


def checked_id(value: str) -> str:
    """Return an id another program gave, fit to be put on a command line or into an address; refuses anything else."""
    if not _ID.fullmatch(value) or ".." in value:
        raise OutsideRefused("failed", "the session has an id that cannot be used")
    return value


def refusal_of(error: AcpError, *, missing: str = "gone") -> OutsideRefused:
    """Return why a request came to nothing, by the code it was answered with. ``missing``: what an unknown thing means."""
    if isinstance(error, AcpClosed):
        return OutsideRefused("failed", error.detail)
    code = {
        AUTH_REQUIRED: "not_signed_in", METHOD_NOT_FOUND: "too_old",
        _RESOURCE_NOT_FOUND: missing, _INVALID_PARAMS: missing,
    }.get(error.code, "failed")
    return OutsideRefused(code, error.detail)


async def _refuse(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    del params
    if method == "session/request_permission":
        return {"outcome": {"outcome": "cancelled"}}
    raise AcpError(METHOD_NOT_FOUND, f"{method} is not supported")


class RpcTalk:
    """A program spoken to with JSON-RPC over its standard input and output."""

    def __init__(self, *, on_request: Callable[[str, dict[str, Any]], Awaitable["dict[str, Any] | None"]] = _refuse) -> None:
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._connection = AcpConnection(on_notification=self._heard, on_request=on_request)
        # What it said of itself as it was begun.
        self.greeting: dict[str, Any] = {}

    @property
    def alive(self) -> bool:
        return self._connection.alive

    def _heard(self, method: str, params: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            listener(method, params)

    async def begin(self, argv: Sequence[str], *, cwd: str, env: Mapping[str, str]) -> None:
        try:
            await self._connection.open(argv, cwd=cwd, env=env)
        except OSError as exc:
            raise OutsideRefused("failed", str(exc)) from exc

    async def ask(self, method: str, params: dict[str, Any], *, timeout: float = REQUEST_SECONDS, missing: str = "gone") -> Any:
        """Send a request and return its answer; raises ``OutsideRefused`` for any other end."""
        try:
            return await self._connection.request(method, params, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise OutsideRefused("timeout", self._tail()) from exc
        except AcpError as exc:
            refused = refusal_of(exc, missing=missing)
            if exc.code == INTERNAL_ERROR and self._tail():
                refused = OutsideRefused(refused.code, f"{refused.detail} | {self._tail()}")
            raise refused from exc

    def tell(self, method: str, params: dict[str, Any]) -> None:
        self._connection.notify(method, params)

    @contextlib.contextmanager
    def listening(self, listener: Callable[[str, dict[str, Any]], None]):
        """Hand what the program says of itself (method, params) to ``listener`` meanwhile."""
        self._listeners.append(listener)
        try:
            yield
        finally:
            self._listeners.remove(listener)

    def _tail(self) -> str:
        return " | ".join(list(self._connection.stderr_tail)[-3:])[:400]

    async def end(self) -> None:
        await self._connection.close(CLOSE_SECONDS)


class AcpTalk(RpcTalk):
    """An agent spoken to over ACP v1."""

    async def begin(self, argv: Sequence[str], *, cwd: str, env: Mapping[str, str]) -> None:
        from nekopower.acp.handshake import initialize_params

        await super().begin(argv, cwd=cwd, env=env)
        answer = await self.ask("initialize", initialize_params(), timeout=READY_SECONDS)
        self.greeting = answer if isinstance(answer, dict) else {}

    def can(self, name: str) -> bool:
        """Whether it declares a session capability (``list``, ``delete``, ``resume``, ...); ``load`` is its own flag."""
        said = self.greeting.get("agentCapabilities")
        said = said if isinstance(said, Mapping) else {}
        if name == "load":
            return said.get("loadSession") is True
        sessions = said.get("sessionCapabilities")
        value = sessions.get(name) if isinstance(sessions, Mapping) else None
        return value is True or isinstance(value, Mapping)

    async def sessions(
        self, *, cwd: str | None = None, limit: int = 0, since: float | None = None, meta: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Go through its sessions (``session/list``), page by page, until ``limit`` or one older than ``since``.

        Most agents tell the latest first, and none promises to: one that is
        older ends it only where all of its page is.
        """
        from nekopower.outside.types import seconds

        cursor: str | None = None
        told = 0
        seen: set[str] = set()
        while True:
            params: dict[str, Any] = {}
            if cwd:
                params["cwd"] = cwd
            if cursor:
                params["cursor"] = cursor
            if meta:
                params["_meta"] = dict(meta)
            answer = await self.ask("session/list", params)
            page = answer.get("sessions") if isinstance(answer, Mapping) else None
            if not isinstance(page, list):
                # That it told no list is not that there is nothing.
                raise OutsideRefused("failed", "it answered with something that is no list of sessions")
            page = [item for item in page if isinstance(item, dict)]
            fresh = 0
            for item in page:
                changed = seconds(item.get("updatedAt"))
                if since is not None and changed is not None and changed < since:
                    continue
                fresh += 1
                yield item
                told += 1
                if limit and told >= limit:
                    return
            cursor = answer.get("nextCursor") if isinstance(answer, Mapping) else None
            # The same place again would go on for ever.
            if not isinstance(cursor, str) or not cursor or cursor in seen or (page and not fresh):
                return
            seen.add(cursor)

    async def replayed(self, method: str, params: dict[str, Any], *, timeout: float = 300.0) -> list[dict[str, Any]]:
        """Send a request that has a session's history sent before it is answered; returns those updates."""
        sent: list[dict[str, Any]] = []

        def hear(told: str, about: dict[str, Any]) -> None:
            update = about.get("update")
            if told == "session/update" and about.get("sessionId") == params["sessionId"] and isinstance(update, dict):
                sent.append(update)

        with self.listening(hear):
            await self.ask(method, params, timeout=timeout)
        return sent

    async def loaded(self, foreign_id: str, cwd: str, *, timeout: float = 300.0) -> list[dict[str, Any]]:
        """Open a session (``session/load``), and return the updates its history is sent as; it is closed again where that can be asked.

        Not for a kind whose program changes a session as it opens it.
        """
        sent = await self.replayed(
            "session/load", {"sessionId": foreign_id, "cwd": cwd, "mcpServers": []}, timeout=timeout,
        )
        if self.can("close"):
            with contextlib.suppress(OutsideRefused):
                await self.ask("session/close", {"sessionId": foreign_id}, timeout=10.0)
        return sent


class HttpTalk:
    """A program started as a service on this computer, and asked over HTTP."""

    def __init__(self, base: str, headers: Mapping[str, str], process: "subprocess.Popen[bytes] | None") -> None:
        import httpx2 as httpx

        self._process = process
        # Straight to this computer: a proxy the user has set is for the way out.
        self._client = httpx.AsyncClient(base_url=base, headers=dict(headers), timeout=REQUEST_SECONDS, trust_env=False)

    @property
    def alive(self) -> bool:
        return self._process is None or self._process.poll() is None

    async def ask(self, method: str, path: str, *, params: Mapping[str, Any] | None = None, body: Any = None) -> Any:
        """Send a request and return the JSON it is answered with (None for nothing); raises ``OutsideRefused`` otherwise."""
        import httpx2 as httpx

        try:
            answer = await self._client.request(method, path, params=dict(params or {}), json=body if body is not None else None)
        except httpx.TimeoutException as exc:
            raise OutsideRefused("timeout") from exc
        except httpx.HTTPError as exc:
            raise OutsideRefused("failed", str(exc) or type(exc).__name__) from exc
        if answer.status_code >= 400:
            code = {401: "not_signed_in", 403: "not_signed_in", 404: "gone", 405: "too_old", 409: "in_use", 423: "in_use"}
            raise OutsideRefused(code.get(answer.status_code, "failed"), f"{answer.status_code} {answer.text[:300]}")
        if not answer.content.strip():
            return None
        try:
            return answer.json()
        except ValueError as exc:
            raise OutsideRefused("failed", "it answered with something that is not JSON") from exc

    async def end(self) -> None:
        await self._client.aclose()
        process = self._process
        if process is not None and process.poll() is None:
            await to_thread_through_cancellation(_put_down, process)


def _put_down(process: "subprocess.Popen[bytes]") -> None:
    """Blocking: end a process with what it started, and wait for it to be gone: one that nobody collects stays on as a dead one (POSIX)."""
    kill_tree(process)
    _wait(process, 5.0)


def _run(argv: Sequence[str], cwd: str, env: Mapping[str, str], seconds: float) -> tuple[int, bytes, bytes]:
    """Blocking: run a command to its end, with nothing to read; what it says is kept, and the whole of it."""
    from utils import process_creation

    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "cwd": cwd, "env": dict(env),
    }
    if sys.platform == "win32":
        options["creationflags"] = _CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    process = process_creation.popen(list(argv), **options)
    try:
        said, wrong = process.communicate(timeout=seconds)
    except BaseException:
        kill_tree(process)
        process.communicate()
        raise
    return process.returncode, said, wrong


class Talks:
    """The programs that are up, by who asked for what of which account. One of these for the whole host."""

    def __init__(self, *, kept: float = KEPT_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._kept = kept
        self._clock = clock
        self._up: dict[Hashable, Any] = {}
        self._used: dict[Hashable, float] = {}
        self._in_use: dict[Hashable, int] = {}
        self._locks: dict[Hashable, asyncio.Lock] = {}
        self._sweeper: asyncio.Task[None] | None = None
        # What is being ended, whoever waits for it or not, with whose it is; and the commands that run, by whose they are.
        self._ending: dict[asyncio.Task[None], Hashable] = {}
        self._running: dict[Hashable, set[asyncio.Future[None]]] = {}
        # The kinds of which nothing is begun just now (``held_back``).
        self._held_back: dict[str, asyncio.Event] = {}
        self._closed = False

    @contextlib.asynccontextmanager
    async def talk(self, place: Place, name: str, begin: Callable[[], Awaitable[Any]]) -> AsyncIterator[Any]:
        """Have the talk ``name`` of a place, begun by ``begin`` where none is up; it stays up a while after."""
        if self._closed:
            raise OutsideRefused("failed", "the host is shutting down")
        # One that is up with another program than is used now is left to end by itself.
        key = (*place.key, name, place.program)
        while True:
            await self.may_begin(place.kind)
            async with self._locks.setdefault(key, asyncio.Lock()):
                if place.kind in self._held_back:
                    # Since this waited for its turn. (Not waited for in here: ``let_go`` waits for whoever is.)
                    continue
                held = self._up.get(key)
                if held is not None and not held.alive:
                    del self._up[key]
                    await self._put_away(place.key, held)
                    held = None
                if held is None:
                    held = await begin()
                    if self._closed:
                        # The host went on its way while this was started: ``close`` did not see it.
                        await self._put_away(place.key, held)
                        raise OutsideRefused("failed", "the host is shutting down")
                    self._up[key] = held
                self._in_use[key] = self._in_use.get(key, 0) + 1
                break
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.ensure_future(self._sweep())
        try:
            yield held
        finally:
            self._in_use[key] -= 1
            self._used[key] = self._clock()

    def acp(self, place: Place, args: Sequence[str], *, cwd: str = "", name: str = "acp"):
        """Have the place's agent over ACP, started with ``args``. One for each folder it is started in."""
        folder = cwd or str(Path.home())

        async def begin() -> AcpTalk:
            return await _begun(AcpTalk(), [*place.command, *args], folder, place.environment)

        return self.talk(place, f"{name}:{folder}", begin)

    async def run(
        self, place: Place, args: Sequence[str], *, cwd: str = "", timeout: float = REQUEST_SECONDS, ok: Iterable[int] = (0,),
    ) -> str:
        """Run a command of the place's program to its end and return what it said; raises ``OutsideRefused`` where it fails."""
        await self.may_begin(place.kind)
        over: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        running = self._running.setdefault(place.key, set())
        running.add(over)
        try:
            code, said, wrong = await to_thread_through_cancellation(
                _run, [*place.command, *args], cwd or str(Path.home()), place.environment, timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise OutsideRefused("timeout") from exc
        except OSError as exc:
            raise OutsideRefused("failed", str(exc)) from exc
        finally:
            running.discard(over)
            over.set_result(None)
        if code not in ok:
            raise OutsideRefused("failed", (wrong or said).decode("utf-8", "replace")[-600:])
        if len(said) > OUTPUT_MAX_BYTES:
            raise OutsideRefused("failed", "it said more than can be read")
        return said.decode("utf-8", "replace")

    async def _sweep(self) -> None:
        """End what was not used for a while."""
        while self._up:
            await asyncio.sleep(min(5.0, max(0.05, self._kept / 3)))
            now = self._clock()
            for key in [key for key, used in self._used.items() if now - used >= self._kept and not self._in_use.get(key)]:
                async with self._locks[key]:
                    if self._in_use.get(key):
                        continue
                    self._used.pop(key, None)
                    held = self._up.pop(key, None)
                if held is not None:
                    await self._put_away(key[:2], held)

    async def _put_away(self, whose: Hashable, held: Any) -> None:
        """End a talk nobody can have any more: to its end, whoever waits for it is there still or not (``let_go`` and ``close`` wait)."""
        ending = asyncio.ensure_future(_ended(held))
        self._ending[ending] = whose
        ending.add_done_callback(self._ending.pop)
        await asyncio.shield(ending)

    @contextlib.asynccontextmanager
    async def held_back(self, kind: str) -> AsyncIterator[None]:
        """Begin nothing of a kind meanwhile: whoever asks for something waits. For one at a time."""
        again = self._held_back[kind] = asyncio.Event()
        try:
            yield
        finally:
            del self._held_back[kind]
            again.set()

    async def may_begin(self, kind: str) -> None:
        """Wait for as long as nothing of a kind is begun (``held_back``)."""
        while (again := self._held_back.get(kind)) is not None:
            await again.wait()

    async def let_go(self, kind: str, account: str) -> None:
        """End what is up for an account, what is only being started too, and wait for its commands; its directory is about to change."""
        for key in [key for key in self._locks if key[:2] == (kind, account)]:
            async with self._locks[key]:
                self._used.pop(key, None)
                held = self._up.pop(key, None)
            if held is not None:
                await self._put_away((kind, account), held)
        # Those that were about to end by themselves as well: they are not up any more, and may have its files open still.
        while ending := [each for each, whose in self._ending.items() if whose == (kind, account)]:
            await asyncio.wait(ending)
        while running := self._running.get((kind, account)):
            await asyncio.wait(running)

    async def let_go_of_all(self, kind: str) -> None:
        """The same for every account of a kind: its program is about to be removed."""
        whose = {tuple(key[:2]) for key in (*self._locks, *self._ending.values(), *self._running)}
        for _kind, account in [each for each in whose if each[0] == kind]:
            await self.let_go(kind, account)

    async def close(self) -> None:
        self._closed = True
        if self._sweeper is not None:
            self._sweeper.cancel()
        held, self._up = list(self._up.values()), {}
        # Those the sweeper was about to end as well: it has them no more, and nobody else does.
        await asyncio.gather(*(_ended(item) for item in held), *self._ending, return_exceptions=True)


async def _begun(
    talk: Any, argv: Sequence[str], cwd: str, env: Mapping[str, str], greet: Callable[[Any], Awaitable[None]] | None = None,
) -> Any:
    """Start a program and say to it what comes first (``greet``); one that does not get so far is ended."""
    try:
        await talk.begin(argv, cwd=cwd, env=env)
        if greet is not None:
            await greet(talk)
    except BaseException:
        await asyncio.shield(_ended(talk))
        raise
    return talk


async def _ended(talk: Any) -> None:
    try:
        await talk.end()
    except Exception:  # noqa: BLE001 - it is let go of either way
        logger.warning("a program that was asked about its sessions did not end cleanly", exc_info=True)


def _said(lines: Sequence[str]) -> str:
    """The last of what a service wrote, to be shown: without what may be the password it gave out, or what is in one."""
    return _SECRET.sub("…", " | ".join(lines[-3:]))[:600]


async def served(
    place: Place, args: Sequence[str], *, cwd: str = "", ready: Callable[[str], tuple[str, Mapping[str, str]] | None],
    environment: Mapping[str, str] | None = None, seconds: float = READY_SECONDS,
) -> HttpTalk:
    """Start a program as a service, and return the talk with it once a line it writes tells where it is.

    ``ready`` is given each line it writes (of either kind), and returns the
    address and the headers to ask with, or None for a line that does not
    tell. What it writes after that is read and dropped: a pipe nobody reads
    stops the program.
    """
    from utils import process_creation

    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
        "cwd": cwd or str(Path.home()), "env": dict(environment if environment is not None else place.environment),
    }
    if sys.platform == "win32":
        options["creationflags"] = _CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    loop = asyncio.get_running_loop()
    found: asyncio.Future[tuple[str, Mapping[str, str]]] = loop.create_future()
    started: list[Any] = []

    def start() -> Any:
        started.append(process_creation.popen([*place.command, *args], **options))
        return started[0]

    try:
        process = await to_thread_through_cancellation(start)
    except OSError as exc:
        raise OutsideRefused("failed", str(exc)) from exc
    except asyncio.CancelledError:
        # It was started all the same (that is waited for), and nobody has it.
        for left in started:
            await asyncio.shield(to_thread_through_cancellation(_put_down, left))
        raise
    last: list[str] = []

    def settle(value: tuple[str, Mapping[str, str]] | None) -> None:
        if found.done():
            return
        if value is None:
            found.set_exception(OutsideRefused("failed", _said(last)))
        else:
            found.set_result(value)

    def read() -> None:
        told = False
        assert process.stdout is not None
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            for raw in process.stdout:
                if told:
                    continue
                line = raw.decode("utf-8", "replace").strip()
                last.append(line)
                value = ready(line)
                if value is not None:
                    told = True
                    loop.call_soon_threadsafe(settle, value)
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(settle, None)

    import threading

    threading.Thread(target=read, name="outside-service-output", daemon=True).start()
    try:
        base, headers = await asyncio.wait_for(found, seconds)
    except BaseException as exc:
        await asyncio.shield(to_thread_through_cancellation(_put_down, process))
        if isinstance(exc, asyncio.TimeoutError):
            raise OutsideRefused("timeout", _said(last)) from exc
        raise
    return HttpTalk(base, headers, process)
