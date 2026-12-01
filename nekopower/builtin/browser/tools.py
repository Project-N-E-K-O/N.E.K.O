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

"""The browser tools a task agent calls (``BROWSER_TOOLS`` in the prompts).

Each call is one small step on the browser of ``session.py``. Calls are
carried out one after the other in the order they arrive: there is one
browser and one selected page, and a click that ran while a navigation was
still under way would act on a page nobody has looked at.

The answer to a call is text in the layout Chrome DevTools MCP uses: what
was done, an open dialog if there is one, the list of pages when it matters,
and the snapshot of the page when one was asked for. Two things are added to
keep a task to few steps: navigating, opening and selecting a page always
answer with the page's snapshot, and so does an action after which the page
turned out to be another document (the old uids are of no use then).

A snapshot has an upper size (``BROWSER_SNAPSHOT_MAX_TOKENS``). A longer one
is cut at the end of a line and says so, with the offset to read on from.
The screenshot tool hands its picture back as a picture, never as text.

What was done and what the page then looked like are told apart: an action
that was carried out is answered as done even when the page could not be
read afterwards, so that it is not carried out a second time.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from nekopower.builtin.browser.cdp import CdpClosed, CdpError, CdpTimeout
from nekopower.builtin.browser.session import BrowserError, BrowserSession, Page, bounded
from nekopower.builtin.browser.snapshot import Snapshot, format_lines
from nekopower.host.capabilities import (
    BROWSER_CLOSED_BY_USER,
    BROWSER_CLOSED_DURING_CALL_BY_USER,
    BROWSER_NO_LONGER_OPEN,
    BuiltinImage,
    BuiltinOutcome,
)

logger = logging.getLogger(__name__)

TOOL_PREFIX = "browser_"
# How many open pages the list of pages names.
PAGES_LISTED = 12
# Byte ceiling of one screenshot handed to a model: the same as a screenshot
# of the desktop (``nekopower.builtin.desktop.SCREENSHOT_MAX_BYTES``). Three
# screenshots stay in a task agent's context, whichever tools took them.
SCREENSHOT_MAX_BYTES = 200 * 1024


def cap_lines(lines: list[str], max_tokens: int) -> tuple[str, int]:
    """Return as many whole lines as fit in ``max_tokens``, and how many that is. Blocking (tokenizes)."""
    from utils.tokenize import truncate_to_tokens

    text = "\n".join(lines)
    cut = truncate_to_tokens(text, max_tokens)
    if len(cut) >= len(text):
        return text, len(lines)
    # The whole entries that fit, by their lengths. Not by the line breaks in
    # what was cut: an entry may hold line breaks of its own.
    shown, used = 0, 0
    for line in lines:
        used += len(line) + (1 if shown else 0)
        if used > len(cut):
            break
        shown += 1
    if shown:
        return "\n".join(lines[:shown]), shown
    # One line longer than everything allowed (a page that is one block of
    # text): its beginning, so that the note about where to read on, which
    # comes after it, is not cut off further down the way.
    left = max(0, len(lines[0]) - len(cut))
    return f"{cut} [... {left} more characters of this line are not shown]", 1


# The longest any call waits for a page, whatever ``timeout`` the model gave
# it: the calls of a browser are carried out one after the other, and a wait
# holds up the ones behind it.
MAX_TIMEOUT_SECONDS = 120.0

# Said of a key that was asked for and not pressed, and of an element that
# was to be clicked and was not. When that came about is not said (while text
# was typed before the key, when one of its modifiers went down, when the
# pointer moved over the element): what stopped it follows in the same
# answer, the dialog with its text or that the page has closed.
# What a call is told that would open a browser the user has closed.
CLOSED_BY_USER = BROWSER_CLOSED_BY_USER
CLOSED_DURING_CALL_BY_USER = BROWSER_CLOSED_DURING_CALL_BY_USER
NO_LONGER_OPEN = BROWSER_NO_LONGER_OPEN
_STOPPED_TAKING_INPUT = "the page stopped taking input (it opened a dialog, or closed)"
_NOT_PRESSED = f"was NOT pressed: {_STOPPED_TAKING_INPUT} before the key could be sent."
_NOT_COMPLETED = f"was NOT completed: {_STOPPED_TAKING_INPUT} before the button was pressed and released."
_ONLY_ONE_CLICK = f"The element was clicked once, NOT double clicked: {_STOPPED_TAKING_INPUT} after the first click."


def _seconds(arguments: dict[str, Any]) -> float | None:
    value = arguments.get("timeout")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return min(float(value) / 1000.0, MAX_TIMEOUT_SECONDS)


def _text(arguments: dict[str, Any], name: str) -> str:
    value = arguments.get(name)
    if not isinstance(value, str) or not value:
        raise BrowserError(f"{name} is required")
    return value


class BrowserTools:
    """Carries out browser tool calls: serialized per owner, parallel across distinct owners."""

    supports_owner = True

    def __init__(
        self,
        session: BrowserSession | None = None,
        *,
        tool_prefix: str = TOOL_PREFIX,
        idle_close_seconds: float | None = None,
    ) -> None:
        self._session = session or BrowserSession()
        self._prefix = tool_prefix
        self._idle_close_seconds = idle_close_seconds if (idle_close_seconds is not None and idle_close_seconds > 0) else None
        self._idle_loop: asyncio.AbstractEventLoop | None = None
        self._idle_timer: asyncio.TimerHandle | None = None
        self._idle_close_task: asyncio.Task[None] | None = None
        # Gate coordinating concurrent owner calls with exclusive ``aclose`` lifecycle operations.
        self._gate_cond = asyncio.Condition()
        self._active_calls = 0
        self._closing = False
        self._start_lock = asyncio.Lock()
        self._owner_locks: dict[str | None, asyncio.Lock] = {}
        self._owner_refs: dict[str | None, int] = {}
        self._handlers: dict[str, Callable[[dict[str, Any], str | None], Awaitable[BuiltinOutcome]]] = {
            "navigate_page": self._navigate_page,
            "take_snapshot": self._take_snapshot,
            "click": self._click,
            "hover": self._hover,
            "fill": self._fill,
            "fill_form": self._fill_form,
            "type_text": self._type_text,
            "press_key": self._press_key,
            "take_screenshot": self._take_screenshot,
            "list_pages": self._list_pages,
            "select_page": self._select_page,
            "new_page": self._new_page,
            "close_page": self._close_page,
            "wait_for": self._wait_for,
            "handle_dialog": self._handle_dialog,
            "upload_file": self._upload_file,
            "drag": self._drag,
        }

    def _cancel_idle_timer(self, *, cancel_task: bool = True) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        task = self._idle_close_task
        if cancel_task and task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _arm_idle_timer(self) -> None:
        if self._idle_close_seconds is None or self._closing or self._active_calls > 0:
            return
        if not self._session.holds_a_browser:
            return
        self._cancel_idle_timer(cancel_task=False)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._idle_loop = loop
        self._idle_timer = loop.call_later(self._idle_close_seconds, self._on_idle_timeout)

    def _on_idle_timeout(self) -> None:
        self._idle_timer = None
        if self._active_calls > 0 or self._closing or not self._session.holds_a_browser:
            return
        if self._idle_close_task is not None and not self._idle_close_task.done():
            return
        task = asyncio.ensure_future(self._run_idle_close())
        self._idle_close_task = task
        task.add_done_callback(self._idle_close_done)

    def _idle_close_done(self, task: asyncio.Task[None]) -> None:
        if self._idle_close_task is task:
            self._idle_close_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.warning("idle headless browser cleanup failed", exc_info=exc)

    async def _run_idle_close(self) -> None:
        from config.nekopower_settings import BROWSER_CLOSE_AT_END_ALL_SECONDS

        # Hold the closing gate across BOTH graceful close and fallback kill so no arriving call
        # can slip in via _enter_call(), cancel this cleanup, or race with a live kill thread.
        async with self._enter_close(idle_check=True) as should_close:
            if not should_close:
                return
            self._session.no_longer_wanted()
            self._session.stop_starting()
            closed_in_time = True
            try:
                # asyncio.timeout cancels the current task rather than spawning a child task,
                # so task-identity guards never treat this cleanup as another caller.
                async with asyncio.timeout(BROWSER_CLOSE_AT_END_ALL_SECONDS):
                    await self._session.close()
            except asyncio.TimeoutError:
                closed_in_time = False
                logger.warning("idle headless browser did not close in time; killing it")
            if closed_in_time and self.holds_a_browser():
                closed_in_time = False
                logger.warning("idle headless browser remained unclosed; killing it")
            if not closed_in_time:
                kill_task = asyncio.ensure_future(asyncio.to_thread(self._session.kill))
                try:
                    await asyncio.shield(kill_task)
                finally:
                    if not kill_task.done():
                        await kill_task

    def _owner_lock(self, owner: str | None) -> asyncio.Lock:
        lock = self._owner_locks.get(owner)
        if lock is None:
            lock = self._owner_locks[owner] = asyncio.Lock()
        return lock

    @contextlib.asynccontextmanager
    async def _hold_owner_lock(self, owner: str | None) -> AsyncIterator[None]:
        lock = self._owner_lock(owner)
        self._owner_refs[owner] = self._owner_refs.get(owner, 0) + 1
        try:
            async with lock:
                yield
        finally:
            remaining = self._owner_refs.get(owner, 1) - 1
            if remaining <= 0:
                self._owner_refs.pop(owner, None)
                if owner is not None and self._owner_locks.get(owner) is lock:
                    self._owner_locks.pop(owner, None)
            else:
                self._owner_refs[owner] = remaining

    @contextlib.asynccontextmanager
    async def _enter_call(self) -> AsyncIterator[None]:
        async with self._gate_cond:
            await self._gate_cond.wait_for(lambda: not self._closing)
            self._cancel_idle_timer()
            self._active_calls += 1
        try:
            yield
        finally:
            async with self._gate_cond:
                self._active_calls -= 1
                if self._active_calls == 0:
                    self._gate_cond.notify_all()
                    self._arm_idle_timer()

    @contextlib.asynccontextmanager
    async def _enter_close(self, *, idle_check: bool = False) -> AsyncIterator[bool]:
        async with self._gate_cond:
            if idle_check:
                if self._closing or self._active_calls > 0 or not self._session.holds_a_browser:
                    yield False
                    return
                self._cancel_idle_timer(cancel_task=False)
                self._closing = True
            else:
                await self._gate_cond.wait_for(lambda: not self._closing)
                self._cancel_idle_timer()
                self._closing = True
                try:
                    await self._gate_cond.wait_for(lambda: self._active_calls == 0)
                except BaseException:
                    self._closing = False
                    self._gate_cond.notify_all()
                    raise
        try:
            yield True
        finally:
            async with self._gate_cond:
                self._closing = False
                self._gate_cond.notify_all()

    @property
    def session(self) -> BrowserSession:
        return self._session

    async def call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        refused: Callable[[], str | None] | None = None,
        reopen_agreement: int | None = None,
        require_open: bool = False,
        owner: str | None = None,
    ) -> BuiltinOutcome:
        """Carry out one call and return its answer; failures come back as text for the model.

        ``refused`` is asked once the call's turn has come and returns why
        it is not to be carried out after all, or None. ``reopen_agreement``
        is the user's agreement to this call opening a browser they closed
        (``reopen_agreed``); without it such a browser stays closed.
        ``require_open`` is set when permission was granted only to reuse an
        already-open visible browser window: if no such window is open when
        the call's turn comes, it does not start or attach a browser.
        Calls with the same ``owner`` run sequentially; calls with different
        ``owner`` values run concurrently on isolated tabs.
        """
        handler = self._handlers.get(tool_name[len(self._prefix) :] if tool_name.startswith(self._prefix) else "")
        if handler is None:
            return BuiltinOutcome(False, f"unknown tool {tool_name}")
        async with self._hold_owner_lock(owner):
            async with self._enter_call():
                try:
                    async with self._start_lock:
                        why = refused() if refused is not None else None
                        if why:
                            return BuiltinOutcome(
                                False, why, denied_reason="settings" if why == "permission denied" else None
                            )
                        if self._session.closed_by_user and not self._session.use_reopen_agreement(reopen_agreement):
                            # The host asks the user before a call gets here; this one
                            # came without their agreement (the browser was closed after
                            # the host looked, or the agreement is another call's).
                            return BuiltinOutcome(False, CLOSED_BY_USER, denied_reason="browser_reopen")
                        if require_open and not self._session.has_open_window:
                            return BuiltinOutcome(False, NO_LONGER_OPEN, denied_reason="browser_closed")
                        try:
                            await self._session.start()
                            if not (
                                tool_name in (self._prefix + "new_page", self._prefix + "list_pages")
                                and owner is not None
                            ):
                                await self._session.ensure_owner_page(owner)
                        finally:
                            self._session.reopening_over()
                    outcome = await handler(arguments, owner)
                    await self._session.refresh_window(owner)
                    return outcome
                except BrowserError as exc:
                    return BuiltinOutcome(False, str(exc))
                except CdpClosed:
                    if self._session.closed_by_user:
                        return BuiltinOutcome(False, CLOSED_DURING_CALL_BY_USER)
                    return BuiltinOutcome(False, "The browser was closed. Call the tool again to start it anew.")
                except CdpTimeout as exc:
                    return BuiltinOutcome(False, f"The browser did not answer in time ({exc}). The page may be busy; try again.")
                except CdpError as exc:
                    return BuiltinOutcome(False, f"The browser refused the action: {exc.message}")
                finally:
                    # However the call ended, stopped included: what it held of
                    # its page is let go of (see ``OBJECT_GROUP``).
                    self._session.reopening_over()
                    if owner is None:
                        await self._session.release_handles()
                    else:
                        await self._session.release_handles(owner=owner)

    async def released(self, *, owner: str | None = None) -> None:
        """A commission let go of the browser: invalidate its uids and free its tabs for reuse."""
        if owner is None:
            async with self._enter_close():
                self._session.release_owner(None)
            self._arm_idle_timer()
            return
        async with self._hold_owner_lock(owner):
            self._session.release_owner(owner, clear_unowned=self._owner_refs.get(None, 0) == 0)
            self._arm_idle_timer()

    def window(self) -> dict[str, Any] | None:
        return self._session.window()

    async def aclose(self, *, keep_window: bool = False) -> None:
        """Close the browser; with ``keep_window``, only one that shows no window the user could go on using.

        ``keep_window`` is for when the tools stop being used and nothing
        was said against the browser itself (they were switched off, or the
        agent model stopped answering). What a call under way leaves is what
        counts: it is waited for, and a browser it is still starting is not
        told to give up.
        """
        if keep_window:
            async with self._enter_close():
                if not self._session.shows_a_window:
                    await self._session.close()
            return
        # Not wanted from here on, and not only once its turn has come: see
        # ``BrowserSession.no_longer_wanted``.
        self._session.no_longer_wanted()
        # A call that is starting the browser holds the tools until it is up:
        # it is told to give up, so that closing does not wait that long.
        self._session.stop_starting()
        async with self._enter_close():
            await self._session.close()

    def kill(self) -> None:
        """Kill the browser outright, whatever call is under way. Blocking; see ``BrowserSession.kill``."""
        loop = self._idle_loop
        if loop is not None and not loop.is_closed():
            try:
                if asyncio.get_running_loop() is loop:
                    self._cancel_idle_timer()
                else:
                    loop.call_soon_threadsafe(self._cancel_idle_timer)
            except RuntimeError:
                loop.call_soon_threadsafe(self._cancel_idle_timer)
        self._session.kill()

    def holds_a_browser(self) -> bool:
        """Whether a browser is still held: after ``aclose``, one that could not be closed."""
        return self._session.holds_a_browser

    def no_longer_wanted(self) -> None:
        """The browser is to be closed by an ``aclose`` that follows; see ``BrowserSession.no_longer_wanted``."""
        self._session.no_longer_wanted()

    def mark_closed_by_user(self) -> None:
        """Record that the user explicitly closed the browser via the console; see ``BrowserSession.mark_closed_by_user``."""
        self._session.mark_closed_by_user()

    def closed_by_user(self) -> bool:
        """Whether the user closed the browser and it has no window since; see ``BrowserSession.closed_by_user``."""
        return self._session.closed_by_user

    def reopen_agreed(self) -> int:
        """The user agreed to the browser being opened again; see ``BrowserSession.reopen_agreed``."""
        return self._session.reopen_agreed()

    def reopen_agreement_over(self, agreement: int | None = None) -> None:
        """The call the user agreed for is over; see ``BrowserSession.reopen_agreement_over``."""
        self._session.reopen_agreement_over(agreement)

    def shows_a_window(self) -> bool:
        """Whether stopping the tasks leaves the browser as it is; see ``BrowserSession.shows_a_window``."""
        return self._session.shows_a_window

    def has_open_window(self) -> bool:
        """Whether a visible browser window is already open or attached; see ``BrowserSession.has_open_window``."""
        return self._session.has_open_window

    def status(self) -> dict[str, Any]:
        """Return non-blocking visibility and ownership status of this browser session."""
        return self._session.status()

    # -- building answers --------------------------------------------------

    def _pages_section(self, owner: str | None = None) -> str:
        from config.nekopower_settings import BROWSER_PAGE_URL_MAX_TOKENS

        selected = self._session.current(owner)
        pages = self._session.pages(owner)
        # The first ones and the selected one; a browser the user is using may have dozens open.
        shown = [page for index, page in enumerate(pages) if index < PAGES_LISTED or page is selected]
        lines = ["## Pages"]
        for page in shown:
            mark = " [selected]" if page is selected else ""
            # An address is as long as a page makes it.
            url = bounded((page.url or "about:blank").replace("\n", " ").replace("\r", " "), BROWSER_PAGE_URL_MAX_TOKENS)
            lines.append(f"{page.id}: {url}{mark}")
        if len(shown) < len(pages):
            lines.append(f"[{len(pages) - len(shown)} more pages are open and not listed here.]")
        return "\n".join(lines)

    async def _snapshot_section(self, snapshot: Snapshot, offset: int = 0, max_tokens: int | None = None) -> str:
        from config.nekopower_settings import BROWSER_SNAPSHOT_MAX_TOKENS

        max_tokens = BROWSER_SNAPSHOT_MAX_TOKENS if max_tokens is None else max_tokens
        # Laid out in a worker thread: a large page is tens of thousands of lines.
        lines = await asyncio.to_thread(format_lines, snapshot.root, verbose=snapshot.verbose)
        total = len(lines)
        offset = max(0, offset)
        parts = ["## Latest page snapshot"]
        unlisted = ""
        if snapshot.unlisted_frames:
            count = snapshot.unlisted_frames
            unlisted = (
                f"[{count} embedded page{'s' if count != 1 else ''} (iframe) on this page "
                f"{'are' if count != 1 else 'is'} not listed: of another site, or more than are read. "
                "What is in them cannot be read or acted on by uid.]"
            )
        if offset >= total:
            parts.append(f"[The snapshot has {total} lines; there is nothing after line {total}.]")
            if unlisted:
                parts.append(unlisted)
            return "\n".join(parts)
        text, shown = await asyncio.to_thread(cap_lines, lines[offset:], max_tokens)
        if offset:
            parts.append(f"[Lines {offset + 1} to {offset + shown} of {total}.]")
        parts.append(text)
        end = offset + shown
        if end < total:
            parts.append(
                f"[The snapshot is cut off here: {end} of {total} lines shown. To read on, call "
                f"{self._prefix}take_snapshot with offset={end}.]"
            )
        if unlisted:
            parts.append(unlisted)
        return "\n".join(parts)

    async def _answer(
        self,
        page: Page | None,
        lines: list[str],
        *,
        snapshot: bool = False,
        pages: bool = False,
        offset: int = 0,
        verbose: bool = False,
        images: tuple[BuiltinImage, ...] = (),
        acted: bool | None = None,
        owner: str | None = None,
    ) -> BuiltinOutcome:
        """Put an answer together. ``acted``: something was done to the page (by default, when ``lines`` say so)."""
        acted = bool(lines) if acted is None else acted
        parts = list(lines)
        if page is not None and page.dialog is not None:
            parts.append(self._session.dialog_notice(page))
            snapshot = False  # The page answers nothing while the dialog is open.
        if pages:
            parts.append(self._pages_section(owner))
        if snapshot and page is not None:
            try:
                taken = await self._session.take_snapshot(page, verbose=verbose, owner=owner)
            except (BrowserError, CdpError, CdpTimeout) as exc:
                if not acted:
                    raise
                # What was done is done. Answered as a failure, it would be
                # done again (a form sent twice); the page is read separately.
                reason = str(exc) if isinstance(exc, BrowserError) else f"{type(exc).__name__}: {exc}"
                parts.append(
                    "The page could not be read afterwards, so no snapshot is shown. What is said above was done: "
                    f"do not repeat it. Call {self._prefix}take_snapshot to read the page. ({reason})"
                )
            else:
                parts.append(await self._snapshot_section(taken, offset, await self._room_for_snapshot(parts)))
        return BuiltinOutcome(True, "\n".join(part for part in parts if part), images)

    @staticmethod
    async def _room_for_snapshot(parts: list[str]) -> int:
        """Return how many tokens the snapshot may take, after what the answer already says.

        The gateway cuts a whole result at ``GATEWAY_RESULT_MAX_TOKENS``,
        from its end: a snapshot that ran past it would lose its last lines
        and the note about where to read on.
        """
        from config.nekopower_settings import BROWSER_SNAPSHOT_MAX_TOKENS, GATEWAY_RESULT_MAX_TOKENS
        from utils.tokenize import count_tokens

        said = "\n".join(part for part in parts if part)
        used = await asyncio.to_thread(count_tokens, said) if said else 0
        # The notes that come with a snapshot (where it was cut, what is not listed) take about this much.
        return min(BROWSER_SNAPSHOT_MAX_TOKENS, max(200, GATEWAY_RESULT_MAX_TOKENS - used - 200))

    async def _after(
        self,
        page: Page,
        done: str,
        arguments: dict[str, Any],
        navigations: int,
        pages: int,
        owner: str | None = None,
    ) -> BuiltinOutcome:
        """Answer an action: with a snapshot when asked for one, or when the page became another document."""
        if not self._session.is_open(page):
            # A button that closes its own window (a sign-in or consent popup).
            return await self._answer(None, [done, "The page it was on has closed."], pages=True, owner=owner)
        lines = [done]
        moved = page.navigations != navigations
        if moved and not arguments.get("includeSnapshot"):
            lines.append("The page changed to another document; its snapshot follows.")
        return await self._answer(
            page,
            lines,
            snapshot=bool(arguments.get("includeSnapshot")) or moved,
            pages=len(self._session.pages(owner)) != pages,
            owner=owner,
        )

    # -- the tools -----------------------------------------------------------

    async def _navigate_page(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        kind = arguments.get("type") or ("url" if arguments.get("url") else None)
        if kind is None:
            raise BrowserError("Either URL or a type is required.")
        done = await self._session.navigate(page, str(kind), arguments.get("url"), _seconds(arguments))
        return await self._answer(page, [done], snapshot=True, pages=True, owner=owner)

    async def _take_snapshot(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        offset = arguments.get("offset")
        return await self._answer(
            page,
            [],
            snapshot=True,
            offset=int(offset) if isinstance(offset, (int, float)) and not isinstance(offset, bool) else 0,
            verbose=arguments.get("verbose") is True,
            owner=owner,
        )

    async def _click(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        uid = _text(arguments, "uid")
        before, pages = page.navigations, len(self._session.pages(owner))
        double = arguments.get("dblClick") is True
        clicks = await self._session.click(page, uid, double=double)
        if clicks >= (2 if double else 1):
            done = f"Successfully {'double clicked' if double else 'clicked'} on the element"
        elif clicks:
            # The first click of a double click made the page ask something
            # (a button that wants a "sure?" first): no double click came of it.
            done = _ONLY_ONE_CLICK
        else:
            # Said outright: read as clicked, what the click was for would be taken for done.
            done = f"The {'double click' if double else 'click'} on the element {_NOT_COMPLETED}"
        return await self._after(page, done, arguments, before, pages, owner)

    async def _hover(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        before, pages = page.navigations, len(self._session.pages(owner))
        await self._session.hover(page, _text(arguments, "uid"))
        return await self._after(page, "Successfully hovered over the element", arguments, before, pages, owner)

    async def _fill(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        value = arguments.get("value")
        if not isinstance(value, str):
            raise BrowserError("value is required")
        before, pages = page.navigations, len(self._session.pages(owner))
        await self._session.fill_many(page, [(_text(arguments, "uid"), value)])
        return await self._after(page, "Successfully filled out the element", arguments, before, pages, owner)

    async def _fill_form(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        elements = arguments.get("elements")
        if not isinstance(elements, list) or not elements:
            raise BrowserError("elements is required: a list of {uid, value}")
        wanted: list[tuple[str, str]] = []
        for item in elements:
            if not isinstance(item, dict) or not isinstance(item.get("uid"), str) or not isinstance(item.get("value"), str):
                raise BrowserError("every element needs a uid and a value, both text")
            wanted.append((item["uid"], item["value"]))
        before, pages = page.navigations, len(self._session.pages(owner))
        await self._session.fill_many(page, wanted)
        return await self._after(page, "Successfully filled out the form", arguments, before, pages, owner)

    async def _type_text(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        text = arguments.get("text")
        if not isinstance(text, str):
            raise BrowserError("text is required")
        submit = arguments.get("submitKey")
        wanted = submit if isinstance(submit, str) and submit else None
        before, pages = page.navigations, len(self._session.pages(owner))
        pressed = await self._session.type_text(page, text, wanted)
        if wanted is None:
            done = "Typed text"
        elif pressed:
            done = f"Typed text + {wanted}"
        else:
            # Said outright: read as "typed and sent", a form that was only
            # typed into would be taken for one that was submitted.
            done = f"Typed text. {wanted} {_NOT_PRESSED}"
        return await self._after(page, done, arguments, before, pages, owner)

    async def _press_key(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        key = _text(arguments, "key")
        before, pages = page.navigations, len(self._session.pages(owner))
        if await self._session.press_key(page, key):
            done = f"Successfully pressed key: {key}"
        else:
            done = f"{key} {_NOT_PRESSED}"
        return await self._after(page, done, arguments, before, pages, owner)

    async def _take_screenshot(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        from nekopower.builtin.desktop import fit_jpeg

        page = self._session.selected(owner)
        uid = arguments.get("uid")
        full_page = arguments.get("fullPage") is True
        raw = await self._session.screenshot(page, uid=uid if isinstance(uid, str) and uid else None, full_page=full_page)
        encoded = await asyncio.to_thread(fit_jpeg, raw, SCREENSHOT_MAX_BYTES)
        if uid:
            what = f"Took a screenshot of node with uid \"{uid}\"."
        elif full_page:
            what = "Took a screenshot of the full current page."
        else:
            what = "Took a screenshot of the current page's viewport."
        image = BuiltinImage(base64.b64encode(encoded).decode("ascii"), "image/jpeg")
        return await self._answer(page, [what], images=(image,), owner=owner)

    async def _list_pages(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        del arguments
        return await self._answer(self._session.current(owner), [], pages=True, owner=owner)

    async def _select_page(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = await self._session.select_page(
            arguments.get("pageId"), bring_to_front=arguments.get("bringToFront") is True, owner=owner
        )
        return await self._answer(page, [], snapshot=True, pages=True, owner=owner)

    async def _new_page(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = await self._session.new_page(
            _text(arguments, "url"),
            background=arguments.get("background") is True,
            timeout=_seconds(arguments),
            owner=owner,
        )
        # The tab is open whether or not its page can be read.
        return await self._answer(page, [], snapshot=True, pages=True, acted=True, owner=owner)

    async def _close_page(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        await self._session.close_page(arguments.get("pageId"), owner=owner)
        return await self._answer(self._session.current(owner), [], pages=True, owner=owner)

    async def _wait_for(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        import json

        page = self._session.selected(owner)
        texts = arguments.get("text")
        if isinstance(texts, str):
            texts = [texts]
        if not isinstance(texts, list) or not texts or not all(isinstance(item, str) and item for item in texts):
            raise BrowserError("text is required: a non-empty list of texts")
        await self._session.wait_for(page, texts, _seconds(arguments))
        return await self._answer(
            page, [f"Element matching one of {json.dumps(texts, ensure_ascii=False)} found."], snapshot=True, owner=owner
        )

    async def _handle_dialog(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        action = arguments.get("action")
        if action not in ("accept", "dismiss"):
            raise BrowserError("action must be accept or dismiss")
        prompt = arguments.get("promptText")
        done = await self._session.handle_dialog(page, action == "accept", prompt if isinstance(prompt, str) else None)
        return await self._answer(page, [done], owner=owner)

    async def _upload_file(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        uid = _text(arguments, "uid")
        file_path = _text(arguments, "filePath")
        before, pages = page.navigations, len(self._session.pages(owner))
        await self._session.upload_file(page, uid, file_path)
        return await self._after(page, f"File uploaded from {file_path}.", arguments, before, pages, owner)

    async def _drag(self, arguments: dict[str, Any], owner: str | None = None) -> BuiltinOutcome:
        page = self._session.selected(owner)
        from_uid = _text(arguments, "from_uid")
        to_uid = _text(arguments, "to_uid")
        before, pages = page.navigations, len(self._session.pages(owner))
        await self._session.drag(page, from_uid, to_uid)
        return await self._after(page, "Successfully dragged an element", arguments, before, pages, owner)
