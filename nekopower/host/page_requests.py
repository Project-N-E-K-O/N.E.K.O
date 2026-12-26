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

"""What a page asked for of which it never heard back: whether that was taken, and that it is not taken after all.

A page gives each request that must not be done twice a number of its own
(something said to a task agent, work handed over, an answer). Where no reply
came, the page does not know whether the host has it: said again, it might be
heard twice. So it asks by the number (``settle``), and is told one of two
things: it was taken; or it was not, and will not be, should it come yet.

What is under way, and what was done lately, is known here, with the reply. What
was said or handed over is on record by its number as well
(``Ledger.request_on_record``), for a page that asks a host that was started
since. No number ever goes to a model.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

# How many requests are remembered, each with its reply; and as many that are not to be taken any more.
REQUESTS_KEPT = 500
# How long a page that asks what became of one waits for it to be done. It asks again.
SETTLE_WAIT_SECONDS = 10.0


class CalledOff(Exception):
    """The page was told that this was not taken: it came too late."""


def _reply_of(known: dict[str, Any]) -> dict[str, Any]:
    """What is on record of a request, as it was answered: the ``run`` is the one that began with it, whichever is under way by now."""
    return {name: known[name] for name in ("commission_id", "run")}


class PageRequests:
    """The requests of pages, by their numbers. ``on_record``: as ``Ledger.request_on_record``."""

    def __init__(self, on_record: Callable[..., Awaitable[dict[str, Any] | None]]) -> None:
        self._on_record = on_record
        self._seen: OrderedDict[str, asyncio.Future[dict[str, Any]]] = OrderedDict()
        self._called_off: OrderedDict[str, None] = OrderedDict()

    async def once(
        self, number: str, do: Callable[[], Awaitable[dict[str, Any]]], commission_id: str | None = None
    ) -> dict[str, Any]:
        """Do what a request asks for, and return its reply; come again, it is not done again, and has the same reply.

        (Or what is on record of it, where the host was started anew since.)
        Done as a task of its own: the page may be gone before it is.
        ``commission_id``: as for ``settle``.
        """
        first = self._seen.get(number)
        if first is None:
            if number in self._called_off:
                # Asked about before it came. (On record all the same, it was: of a host before this one.)
                known = await self._on_record(number, commission_id=commission_id)
                if known is not None and known["taken"]:
                    return {"success": True, **_reply_of(known)}
                raise CalledOff(number)
            first = self._seen[number] = asyncio.ensure_future(self._first(number, do, commission_id))
            # (Whoever asked may be gone: what it failed with is not to be told as never looked at.)
            first.add_done_callback(lambda done: done.cancelled() or done.exception())
            while len(self._seen) > REQUESTS_KEPT and next(iter(self._seen.values())).done():
                self._seen.popitem(last=False)
        return await asyncio.shield(first)

    async def _first(self, number: str, do: Callable[[], Awaitable[dict[str, Any]]], commission_id: str | None) -> dict[str, Any]:
        known = await self._on_record(number, commission_id=commission_id)
        if known is None:
            return await do()
        if not known["taken"]:
            raise CalledOff(number)
        return {"success": True, **_reply_of(known)}

    async def settle(self, number: str, commission_id: str | None = None) -> dict[str, Any]:
        """Return what became of a request: its ``state``, and where it was ``taken`` its reply.

        ``taken``, ``not_taken`` (nor will it be), or ``going`` (asked again
        in a while, it is known). ``commission_id``: what it was said to;
        without, it handed work over.
        """
        first = self._seen.get(number)
        if first is None:
            # With nothing awaited since it was looked for: should it come yet, it is turned away.
            self._called_off[number] = None
            while len(self._called_off) > REQUESTS_KEPT:
                self._called_off.popitem(last=False)
        else:
            await asyncio.wait({first}, timeout=SETTLE_WAIT_SECONDS)
            if not first.done():
                return {"state": "going"}
            failure = asyncio.CancelledError() if first.cancelled() else first.exception()
            if failure is None:
                # (Said to work that was over before it was heard, or work that was over before it began: nobody will be told it
                # any more. As it is of a host that was started since, which has nothing but what is on record.)
                since = await self._on_record(number, commission_id=commission_id)
                if since is not None and not since["taken"]:
                    return {"state": "not_taken"}
                return {**first.result(), "state": "taken"}
            if 400 <= getattr(failure, "status_code", 500) < 500:
                return {"state": "not_taken"}
            # It went wrong on the way: whether anything came of it is on record.
        known = await self._on_record(number, commission_id=commission_id)
        if known is None or not known["taken"]:
            return {"state": "not_taken"}
        return {**_reply_of(known), "state": "taken"}
