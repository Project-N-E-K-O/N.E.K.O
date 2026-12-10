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

"""Sending the reports stored in the ledger's outbox.

A report for the main server is written to the ``outbox`` table first and
sent afterwards (design section 6.6). ``OutboxSender`` does the sending: it
hands each unsent row to a ``send`` callable, marks the row sent when that
returns True, and otherwise tries again later, waiting twice as long after
every failure up to ``OUTBOX_RETRY_MAX_SECONDS``. A report is therefore never
lost because the main server could not be reached at that moment.

Kinds of rows the host writes:

* ``task_result`` - how a commission ended; the fields are those of the agent
  server's existing ``task_result`` event.
* ``question``    - a commission waits for the user to answer or approve.
* ``correction``  - the second round overturned the receipt she was given.
* ``receipt``     - a first round that took longer than its budget concluded.
* ``self_settings_turn_check`` - a settings-scoped turn check handed off to
  ``main_server`` (dropped if older than ``SELF_SETTINGS_TURN_CHECK_TTL_SECONDS``).
* ``builtin_turn_check`` - a "builtin" turn-check verdict handed back to
  ``main_server`` (dropped if older than ``TOOLKIT_TURN_CHECK_TTL_SECONDS``).

Without a ``send`` callable nothing is sent and rows stay in the table; the
callable is attached when the host is connected to the main dialogue.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from nekopower.host.ledger import Ledger, OutboxItem

# Turn-check handoffs: good only for a short while, dropped once delivered.
_TURN_CHECK_HANDOFF_KINDS = frozenset({"self_settings_turn_check", "builtin_turn_check"})


def _turn_check_ttl(kind: str) -> float:
    from config.nekopower_settings import SELF_SETTINGS_TURN_CHECK_TTL_SECONDS, TOOLKIT_TURN_CHECK_TTL_SECONDS

    return float(TOOLKIT_TURN_CHECK_TTL_SECONDS if kind == "builtin_turn_check" else SELF_SETTINGS_TURN_CHECK_TTL_SECONDS)

logger = logging.getLogger(__name__)

# Returns True when the main server took the report.
SendReport = Callable[[OutboxItem], Awaitable[bool]]

# Far beyond any sensible maximum wait, and still a finite float.
_MAX_EXPONENT = 60


def retry_delay(attempts: int) -> float:
    """Return how long to wait after the given number of failed attempts."""
    from config.nekopower_settings import OUTBOX_RETRY_BASE_SECONDS, OUTBOX_RETRY_MAX_SECONDS

    # The exponent is capped before multiplying: 2 ** 1024 no longer fits in a
    # float, and a report can fail that often over a few days.
    exponent = min(max(attempts - 1, 0), _MAX_EXPONENT)
    return min(OUTBOX_RETRY_BASE_SECONDS * (2**exponent), OUTBOX_RETRY_MAX_SECONDS)


class OutboxSender:
    """Delivers outbox rows through ``send``, retrying the ones that fail."""

    def __init__(
        self,
        ledger: Ledger,
        send: SendReport | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._ledger = ledger
        self._send = send
        self._clock = clock
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def attach(self, send: SendReport | None) -> None:
        """Set or remove the callable that delivers reports."""
        self._send = send
        if send is not None:
            self.kick()

    def kick(self) -> None:
        """Note that there may be something to send. Starts the loop on first use."""
        if self._closed or self._send is None:
            return
        self._wake.set()
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._run())

    @staticmethod
    def _turn_check_created_at(item: OutboxItem) -> float:
        raw_created = (item.payload or {}).get("created_at")
        try:
            return float(raw_created) if raw_created is not None else float(item.created_at)
        except (TypeError, ValueError):
            return float(item.created_at)

    async def _prune_expired_turn_checks(self) -> int:
        """Drop any expired turn-check handoff rows regardless of ``next_attempt_at``."""
        now = self._clock()
        dropped = 0
        for item in await self._ledger.outbox_pending(due_by=None, limit=500):
            if item.kind not in _TURN_CHECK_HANDOFF_KINDS:
                continue
            if now - self._turn_check_created_at(item) > _turn_check_ttl(item.kind):
                await self._ledger.outbox_drop(item.id)
                dropped += 1
        return dropped

    async def flush(self) -> int:
        """Try every row that is due now, once. Returns how many were delivered."""
        send = self._send
        if send is None:
            return 0
        delivered = 0
        for item in await self._ledger.outbox_pending(due_by=self._clock()):
            if item.kind == "question" and item.commission_id:
                # The row and its commission are read together, so nothing can
                # change between the two.
                state = await self._ledger.outbox_question_state(item.id)
                if state == "gone":
                    # Removed after this batch was read: the commission
                    # stopped waiting for it, even if it waits for another
                    # question by now.
                    continue
                if state == "stale":
                    # Stored after the commission stopped waiting, when
                    # nothing removed it: out of date, and dropped here.
                    await self._ledger.outbox_drop(item.id)
                    continue
            if item.kind in _TURN_CHECK_HANDOFF_KINDS:
                created_at = self._turn_check_created_at(item)
                if self._clock() - created_at > _turn_check_ttl(item.kind):
                    # Drop expired turn-check handoffs (including after a cold restart).
                    await self._ledger.outbox_drop(item.id)
                    continue
            try:
                accepted = bool(await send(item))
                error = "" if accepted else "not accepted"
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a failed send is retried later
                accepted = False
                error = f"{type(exc).__name__}: {exc}"
            if accepted:
                if item.kind in _TURN_CHECK_HANDOFF_KINDS:
                    # Drop immediately after delivery (and prune expired or unretryable rows
                    # on startup/failure) so raw user_text/reply_text never persist beyond TTL in SQLite.
                    await self._ledger.outbox_drop(item.id)
                else:
                    await self._ledger.outbox_mark_sent(item.id)
                delivered += 1
            else:
                attempts = item.attempts + 1
                next_attempt = self._clock() + retry_delay(attempts)
                if item.kind in _TURN_CHECK_HANDOFF_KINDS:
                    if next_attempt - self._turn_check_created_at(item) > _turn_check_ttl(item.kind):
                        await self._ledger.outbox_drop(item.id)
                        logger.info(
                            "turn-check handoff %s dropped after failed attempt %d (next retry exceeds TTL): %s",
                            item.id,
                            attempts,
                            error,
                        )
                        continue
                await self._ledger.outbox_mark_failed(item.id, error, next_attempt)
                logger.info("report %s not delivered (attempt %d): %s", item.id, attempts, error)
        return delivered

    async def _run(self) -> None:
        pruned_startup = False
        failures = 0
        while not self._closed and self._send is not None:
            self._wake.clear()
            try:
                if not pruned_startup:
                    await self._prune_expired_turn_checks()
                    pruned_startup = True
                await self.flush()
                # Over every unsent row, not only one batch of them.
                due = await self._ledger.outbox_next_due()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the loop must survive a bad round
                # The rows could not be read or updated; that says nothing about
                # whether any are left, so try again after a growing pause.
                failures += 1
                logger.exception("outbox round failed (%d in a row)", failures)
                pause = retry_delay(failures)
            else:
                failures = 0
                if due is None:
                    if self._wake.is_set():
                        # A row arrived while this round was reading.
                        continue
                    # Nothing left; the next kick starts the loop again.
                    return
                pause = max(0.05, due - self._clock())
            try:
                await asyncio.wait_for(self._wake.wait(), pause)
            except asyncio.TimeoutError:
                # The pause ran out without a kick; the next round looks again.
                pass

    async def close(self) -> None:
        self._closed = True
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
