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

"""Who an agent is signed in as and what is left of that account's quota, as the agent itself says it.

Design document ``07``. Both are asked over ACP (``auth/status`` and
``quota/status``), in a process started for nothing else: no session is
opened, no model is asked, and nothing of the account is used up. The files
an agent keeps its sign-in in are never opened: another process that has
them open can make a refresh fail and sign the user out.

Most agents answer neither. That is no error: who is signed in is then not
known (``STATE_UNKNOWN``).

The protocol says what the names, addresses and organizations are for:
showing them to the user. They are not written to a log here, and not taken
for a lasting identifier.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from nekopower.acp.connection import AcpClosed, AcpConnection, AcpError
from nekopower.acp.handshake import HandshakeRefused, initialize_params, negotiate

logger = logging.getLogger(__name__)

STATE_OK = "ok"
STATE_NEEDS_LOGIN = "needs_login"
STATE_UNKNOWN = "unknown"

AUTH_STATUS = "auth/status"
QUOTA_STATUS = "quota/status"
QUOTA_UPDATE = "quota/status_update"
AUTH_UPDATE = "auth/status_update"

# Codes an agent answers with (ACP): not signed in, and the account has nothing left.
AUTH_REQUIRED = -32000
QUOTA_EXHAUSTED = -32003

_TEXT_MAX_CHARACTERS = 200
_POOLS_MAX = 12
_METERS_MAX = 12
# What Claude Code and Codex call the plan itself; the page goes by the same (``agency/summon/accounts.ts``).
_PLAN_POOLS = frozenset({"plan", "codex"})
_POOL_STATES = frozenset({"available", "exhausted", "unavailable"})
_METER_STATES = frozenset({"ok", "warning", "exceeded"})
# How long an agent that does not know yet who is signed in is given to say it after all, in seconds.
_LATE_SECONDS = 10.0
# How long the end of a process asked something is waited for before it is killed, in seconds.
_CLOSE_SECONDS = 3.0


@dataclass(frozen=True, slots=True)
class Identity:
    """Who is signed in, as an agent says it; each part may be missing. Shown to the user, and to no one else."""

    email: str | None = None
    plan: str | None = None
    organization: str | None = None
    label: str | None = None

    @property
    def known(self) -> bool:
        return any((self.email, self.plan, self.organization, self.label))

    def to_json(self) -> dict[str, str | None]:
        return {"email": self.email, "plan": self.plan, "organization": self.organization, "label": self.label}

    @classmethod
    def from_json(cls, value: Any) -> "Identity | None":
        if not isinstance(value, Mapping):
            return None
        read = cls(**{name: _text(value.get(name)) for name in ("email", "plan", "organization", "label")})
        return read if read.known else None

    def is_same_as(self, other: "Identity | None") -> bool:
        """Whether two are one and the same account: one address, and no organization or plan that says otherwise.

        One address can have a personal account and one of a company. Without
        an address nothing is told of either, and they are not taken for one.
        """
        if other is None or not self.email or not other.email or self.email.casefold() != other.email.casefold():
            return False
        return all(
            not mine or not theirs or mine.casefold() == theirs.casefold()
            for mine, theirs in ((self.organization, other.organization), (self.plan, other.plan))
        )

    @property
    def tells_who(self) -> bool:
        """Whether another person would be told from this one by it: a plan or a label alone says nothing of that."""
        return bool(self.email or self.organization)

    def is_again(self, other: "Identity") -> bool:
        """Whether this is seen to be whom another was: by the address where that one's is known, else by the organization.

        Not ``is_same_as``: the plan of a person may be another by now.
        """
        known = "email" if other.email else "organization"
        return bool(getattr(self, known) and getattr(other, known)) and not self.is_other_than(other)

    def is_other_than(self, other: "Identity | None") -> bool:
        """Whether two are certainly not the same account: another address, or another organization with it.

        Not what is left when ``is_same_as`` is not so: a plan changes, and
        what was not said tells nothing.
        """
        if other is None:
            return False
        return any(
            mine and theirs and mine.casefold() != theirs.casefold()
            for mine, theirs in ((self.email, other.email), (self.organization, other.organization))
        )


@dataclass(frozen=True, slots=True)
class Standing:
    """What an agent answered: whether someone is signed in, who, and what is left."""

    state: str = STATE_UNKNOWN
    identity: Identity | None = None
    # As ``read_quota`` returns it; None where the agent tells none.
    quota: dict[str, Any] | None = None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())[:_TEXT_MAX_CHARACTERS]
    return value or None


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _moment(value: Any) -> float | None:
    """Read a time as the protocol writes it (RFC 3339) as seconds since 1970."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _plan_of(account: Mapping[str, Any]) -> str | None:
    """Return the plan an agent names besides what the protocol has a place for (in ``_meta``, under its own name)."""
    meta = account.get("_meta")
    for own in meta.values() if isinstance(meta, Mapping) else ():
        if isinstance(own, Mapping):
            plan = _text(own.get("plan"))
            if plan:
                return plan
    return None


def read_auth(answer: Any) -> tuple[str, Identity | None]:
    """Read an answer to ``auth/status``: the state, and who is signed in (the one in use, where it names several)."""
    if not isinstance(answer, Mapping):
        return STATE_UNKNOWN, None
    said = answer.get("state")
    # ``not_required``: it works without anyone signed in.
    state = {
        "authenticated": STATE_OK, "not_required": STATE_OK, "unauthenticated": STATE_NEEDS_LOGIN,
    }.get(said if isinstance(said, str) else "", STATE_UNKNOWN)
    accounts = answer.get("accounts")
    accounts = [item for item in accounts if isinstance(item, Mapping)] if isinstance(accounts, list) else []
    if state != STATE_OK or not accounts:
        return state, None
    used = next((item for item in accounts if item.get("active") is True), accounts[0])
    identity = Identity(
        email=_text(used.get("email")), plan=_plan_of(used),
        organization=_text(used.get("organization")), label=_text(used.get("label")),
    )
    return state, identity if identity.known else None


def _read_meter(meter: Mapping[str, Any]) -> dict[str, Any] | None:
    name = _text(meter.get("meterId"))
    if name is None:
        return None
    used = _number(meter.get("usedPercent"))
    if used is None:
        amount, limit = _number(meter.get("used")), _number(meter.get("limit"))
        used = 100 * amount / limit if amount is not None and limit is not None and limit > 0 else None
    status = meter.get("status")
    return {
        "id": name,
        "label": _text(meter.get("label")),
        "used_percent": round(max(0, used), 1) if used is not None else None,
        "window": _text(meter.get("window")),
        "resets_at": _moment(meter.get("resetsAt")),
        "status": status if isinstance(status, str) and status in _METER_STATES else None,
    }


def read_quota(answer: Any) -> list[dict[str, Any]] | None:
    """Read an answer to ``quota/status`` (or an update of it) as what a page shows; None where it tells nothing.

    A pool of which nothing is said but its name is left out.
    """
    pools = answer.get("pools") if isinstance(answer, Mapping) else None
    if not isinstance(pools, list):
        return None
    read = []
    for pool in pools:
        name = _text(pool.get("poolId")) if isinstance(pool, Mapping) else None
        if name is None:
            continue
        state = pool.get("state")
        state = state if isinstance(state, str) and state in _POOL_STATES else None
        given = pool.get("meters")
        meters = [
            shown for meter in (given if isinstance(given, list) else [])[:_METERS_MAX]
            if isinstance(meter, Mapping) and (shown := _read_meter(meter)) is not None
        ]
        if state is not None or meters:
            read.append({"id": name, "label": _text(pool.get("label")), "state": state, "meters": meters})
    return read[:_POOLS_MAX] or None


def told_since(had: Mapping[str, Any] | None, pools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return what is left of a quota with what an agent told of it since: of the pools it did not name, what was known stays.

    A process tells of what it came across itself, which need not be all there is.
    """
    known = had.get("pools") if had is not None else None
    now = {pool["id"]: pool for pool in known if isinstance(pool, Mapping) and "id" in pool} if isinstance(known, list) else {}
    now.update((pool["id"], pool) for pool in pools)
    return list(now.values())[:_POOLS_MAX]


def back_at(pools: list[dict[str, Any]] | None) -> float | None:
    """Return when an account that has nothing left has something again, as what was read of its quota says; None where it does not.

    Of the plan itself, where that is used up: what is counted apart for some
    models may be back later, and keeps nothing waiting then.
    """
    gone = [pool for pool in pools or () if pool["state"] == "exhausted"]
    used_up = [meter for pool in [each for each in gone if each["id"] in _PLAN_POOLS] or gone for meter in pool["meters"]]
    return max((meter["resets_at"] for meter in used_up if meter["status"] == "exceeded" and meter["resets_at"]), default=None)


def quota_gone(error: AcpError) -> dict[str, Any] | None:
    """Return what an agent says as it refuses a turn for want of quota (``resets_at``), or None for any other error."""
    if error.code != QUOTA_EXHAUSTED:
        return None
    data = error.data if isinstance(error.data, Mapping) else {}
    return {"resets_at": _moment(data.get("resetsAt"))}


async def ask(
    argv: Sequence[str], *, cwd: str, env: Mapping[str, str], quota: bool, now: float, timeout: float,
) -> Standing:
    """Start an agent, ask who is signed in and (with ``quota``) what is left, and end it.

    Never raises for what the agent does or fails to do: what it did not say
    is not known. ``now`` is written down as when the quota was read;
    ``timeout`` is for all of it together, in seconds, without the end of
    the process. An agent may answer before it has found out who is signed in
    (Codex does: that it does not know), and tell so once it has
    (``auth/status_update``): that is waited for.
    """
    late: asyncio.Queue[tuple[str, Identity | None]] = asyncio.Queue()

    def told(method: str, params: Any) -> None:
        if method == AUTH_UPDATE:
            late.put_nowait(read_auth(params))

    async def refuse(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        del method, params
        # No session is open: there is nothing it could rightly ask.
        return None

    connection = AcpConnection(on_notification=told, on_request=refuse)
    state, identity, pools = STATE_UNKNOWN, None, None
    try:
        async with asyncio.timeout(timeout):
            await connection.open(argv, cwd=cwd, env=env)
            negotiate(await connection.request("initialize", initialize_params()))
            state, identity = read_auth(await connection.request(AUTH_STATUS, {}))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_LATE_SECONDS):
                    while state == STATE_UNKNOWN:
                        state, identity = await late.get()
            if quota and state == STATE_OK:
                pools = read_quota(await connection.request(QUOTA_STATUS, {}))
    except AcpClosed:
        logger.info("an agent asked who is signed in ended before it answered")
    except AcpError as exc:
        # Most agents know neither question.
        logger.debug("an agent did not say who is signed in (%s)", exc.code)
    except (TimeoutError, HandshakeRefused, OSError) as exc:
        logger.info("an agent could not be asked who is signed in (%s)", type(exc).__name__)
    finally:
        with contextlib.suppress(OSError):
            await connection.close(_CLOSE_SECONDS)
    return Standing(
        state=state, identity=identity, quota={"read_at": now, "pools": pools} if pools is not None else None,
    )
