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

"""What a task agent reported done and that was not told as a report, put together with what it reports next, or ends with.

Such a report is kept in one place at a time. A driver keeps those it
held back itself, more being in its queue, until it tells of them with
one that it does not hold back; the host then has them, and keeps what it
holds back for its part, with the commission (``commissions.reported``). So whoever puts them together
has none twice, and none is missing: what the host keeps was reported
before all that a driver tells it of.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any


def together(before: dict[str, Any] | None, now: dict[str, Any]) -> dict[str, Any]:
    """Return a report with what was reported before it, and not told as one.

    Not that a pull request be opened: more was said since, that there be
    none maybe. Whether it is wanted, and allowed, is as the last one says.
    Nor that it be told quietly, where it ends stuck: that was wished for
    work that was done.
    """
    if before is None:
        return now

    def joined(key: str) -> str | None:
        return "\n\n".join(text for text in (before.get(key), now.get(key)) if text) or None

    return {
        **now,
        "summary": joined("summary"),
        "details": joined("details"),
        "delivery": now.get("delivery") or (before.get("delivery") if now.get("status") == "ready" else None),
        "artifacts": list(dict.fromkeys([*(before.get("artifacts") or ()), *(now.get("artifacts") or ())])) or None,
        # (What the user was told of already stays apart from what they are yet to be, ``told_by_now``.)
        **({"told": before["told"]} if before.get("told") else {}),
    }


def after(before: dict[str, Any] | None, text: str, *, artifacts: Iterable[str] = (), delivery: str | None = None) -> dict[str, Any]:
    """Return what is told of work that ends with ``text``, after what was reported done before that: ``text``, ``artifacts``, ``delivery``."""
    if before is None:
        return {"text": text, "artifacts": list(artifacts), "delivery": delivery}
    done = "\n".join(part for part in (before.get("summary"), before.get("details")) if part)
    return {
        "text": "\n\n".join(part for part in (done, text.strip()) if part),
        "artifacts": list(dict.fromkeys([*(before.get("artifacts") or ()), *artifacts])),
        "delivery": delivery or before.get("delivery"),
    }


def within(limit: int, text: str, before: str = "") -> str:
    """Return ``text`` cut to so many tokens, with what was reported ``before`` that ahead of it, where there was anything.

    Both are in it, however long either is: how it ended is not what gives
    way to what was done before, nor the other way round. What was before
    has a third of the room, and what the other leaves.
    """
    from utils.tokenize import count_tokens, truncate_to_tokens

    if not before.strip():
        return truncate_to_tokens(text, limit)
    if not text.strip():
        return truncate_to_tokens(before, limit)
    room = max(0, limit - count_tokens("\n\n"))
    last = truncate_to_tokens(text, room - min(count_tokens(before), room // 3))
    return f"{truncate_to_tokens(before, max(0, room - count_tokens(last)))}\n\n{last}"


def kept_of(noted: str | None) -> dict[str, Any] | None:
    """Return what is kept of a report, as it is on record (``commissions.reported``); None where nothing is."""
    try:
        kept = json.loads(noted) if noted else None
    except ValueError:
        return None
    return kept if isinstance(kept, dict) else None


def told_by_now(kept: dict[str, Any]) -> str:
    """Return a report as it is put on record once the user was told its words, though the work goes on maybe.

    Apart (``told``) from what is reported after that, which they are told
    alone. All of it is kept with what comes of the work, and its files are
    shown then (``whole_of``).
    """
    return json.dumps({"status": kept.get("status"), "told": whole_of(kept)}, ensure_ascii=False)


def whole_of(kept: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return all of what is kept of what was reported, with what the user was told of it already (``told_by_now``)."""
    if kept is None or not isinstance(kept.get("told"), dict):
        return kept
    return together(kept["told"], {name: value for name, value in kept.items() if name != "told"})
