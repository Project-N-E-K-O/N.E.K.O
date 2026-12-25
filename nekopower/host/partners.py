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

"""The partners of a task agent: which other kinds of agents it may ask in for a part of its work.

Design document ``06``, section 4. The user registers them for a session,
each by the runtime it runs in and with a line on what it is good for, and
nothing else makes one. They are kept with the session (``Session.partners``,
as JSON) and hold from its next commission on: the message that opens it
says who they are (``task_agents/partner_work.py``), and a session without
any is told nothing.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

# How long the line the user writes of one may be, in characters; the page counts them as they are typed.
NOTE_MAX_CHARACTERS = 120


class PartnersRefused(ValueError):
    """The partners given for a session cannot be registered; ``code`` says why, for the page to word it."""

    def __init__(self, code: str, **more: Any) -> None:
        self.code = code
        self.more = more
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Partner:
    """One kind of agent a session may ask in."""

    runtime: str
    note: str = ""


def read(kept: str | None) -> tuple[Partner, ...]:
    """Return the partners of a session as its row keeps them; what cannot be read is none."""
    try:
        listed = json.loads(kept) if kept else []
    except (ValueError, RecursionError):
        return ()
    found: dict[str, Partner] = {}
    for item in listed if isinstance(listed, list) else ():
        if isinstance(item, dict) and isinstance(item.get("runtime"), str) and item["runtime"]:
            note = item.get("note")
            found.setdefault(item["runtime"], Partner(item["runtime"], note if isinstance(note, str) else ""))
    return tuple(found.values())


def write(partners: Iterable[Partner]) -> str:
    """Return partners as a session's row keeps them; empty for none."""
    listed = [{"runtime": item.runtime, **({"note": item.note} if item.note else {})} for item in partners]
    return json.dumps(listed, ensure_ascii=False, separators=(",", ":")) if listed else ""


def given(value: Any, *, known: Collection[str], always: Collection[str] = ()) -> tuple[Partner, ...]:
    """Read the partners a page gives for a session; raises ``PartnersRefused`` for what are none.

    ``known`` are the runtimes there are, ``always`` those the session may
    ask in without any being registered: they are left out.
    """
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise PartnersRefused("bad_text", field="partners")
    found: dict[str, Partner] = {}
    for item in value:
        runtime, note = item.get("runtime"), item.get("note")
        if not isinstance(runtime, str) or runtime not in known:
            raise PartnersRefused("partner_unknown", runtime=runtime if isinstance(runtime, str) else "")
        if note is not None and (not isinstance(note, str) or len(note) > NOTE_MAX_CHARACTERS):
            raise PartnersRefused("bad_text", field="note")
        if runtime in always:
            continue
        found[runtime] = Partner(runtime, " ".join((note or "").split()))
    return tuple(found.values())


@dataclass(frozen=True, slots=True)
class Change:
    """What the user does about one kind: ``add`` (with a note), ``note`` (of one that is there still), or ``remove``."""

    does: str
    partner: Partner
    # With ``note``: the one the user had before them as they wrote it, or, where the page cannot tell whether an earlier
    # one of theirs was kept, each it may be; None where the page does not say.
    was: tuple[str, ...] | None = None


def changes(value: Any, *, known: Collection[str], always: Collection[str] = ()) -> tuple[Change, ...]:
    """Read what a page changes of a session's partners; raises ``PartnersRefused`` as ``given`` does.

    One of a runtime there is no more can only be removed.
    """
    if not isinstance(value, list) or not value or not all(isinstance(item, dict) for item in value):
        raise PartnersRefused("bad_text", field="changes")
    found: list[Change] = []
    for item in value:
        does, runtime = item.get("does"), item.get("runtime")
        if does == "remove" and isinstance(runtime, str):
            found.append(Change(does, Partner(runtime)))
        elif does in ("add", "note"):
            was = item.get("was") if does == "note" else None
            if was is not None and not (isinstance(was, list) and all(isinstance(note, str) for note in was)):
                raise PartnersRefused("bad_text", field="was")
            found.extend(Change(does, partner, None if was is None else tuple(was)) for partner in given([item], known=known, always=always))
        else:
            raise PartnersRefused("bad_text", field="changes")
    return tuple(found)


def changed(kept: str | None, wanted: Iterable[Change]) -> str:
    """Return a session's partners with those changes made, as its row keeps them; the others stay as they are.

    A note does not bring back one that was taken away meanwhile: that would
    let it be asked in again, which nobody said. Nor does it take the place
    of another that was written meanwhile, in another window, and that the
    user did not see: whoever asks finds the other one in what comes back.
    """
    partners = {partner.runtime: partner for partner in read(kept)}
    for change in wanted:
        runtime = change.partner.runtime
        if change.does == "remove":
            partners.pop(runtime, None)
        elif change.does == "add" or runtime in partners and (change.was is None or partners[runtime].note in change.was):
            partners[runtime] = change.partner
    return write(partners.values())
