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

"""Opening prompt assembly, base instructions, space brief, repository document listing, and project filing.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from typing import Any

from nekopower.host.ledger import Commission, Session
from nekopower.host.paths import DEFAULT_PROJECT
from .earlier import Earlier, Said, of_before, room_beside, said_earlier, within
from .types import logger, said_together, _REPLY_LANGUAGES, _Session, _SessionAction, _VOICE_ASR_TOLERANCE_NOTE
from .untold import Word


class OpeningMixin:
    """Opening context assembly and project-filing methods."""

    def _base_instructions(
        self, commission: Commission, *, with_gateway: bool, template: Any = None, roster: tuple[Any, ...] = ()
    ) -> str:
        """Return what the host adds to the system prompt of the session a commission is worked on in.

        ``template`` is the preset the session is opened by and ``roster``
        the presets it can start task agents with (``_roster``): after
        what every session is told come the list of those, for a session
        that may start task agents, and then what its own preset says of
        its role.

        Nothing of the commission itself: a session takes several, and its
        system prompt is kept as it was first opened with (the runtime
        reads these again only after the conversation was summed up).
        These instructions describe how the host's capabilities are reached
        and whom the task agent works for. The current workspace brief is
        appended separately when it can be released.

        In that order, which is from what every session is told alike to
        what only this one is: the system prompts of two sessions are then
        the same up to where they differ, and a provider that kept the
        head of one session's requests has it for the other's as well.
        (The runtime puts what it says itself of one session, its working
        directory, behind all of this: ``runtime/prompt.py``.)
        """
        from config.nekopower_settings import (
            TASK_AGENT_PRESET_ROSTER_MAX_TOKENS,
            TASK_AGENT_SESSION_INSTRUCTIONS_MAX_TOKENS,
        )
        from config.prompts import prompts_nekopower as runtime_texts
        from config.prompts import prompts_nekopower_brain as texts
        from config.prompts import prompts_nekopower_presets as presets
        from nekopower.host.templates import model_name
        from nekopower.runtime.prompt import escape_system_prompt_boundary
        from utils.tokenize import count_tokens, truncate_to_tokens

        # Keep cross-session/companion-invariant blocks (gateway note, child frame,
        # preset roster, preset body) ahead of ``SYSTEM_PROMPT_DYNAMIC_BOUNDARY``
        # so global prompt caching applies across companions and spaces; companion-
        # bound framing and space briefs follow the boundary.
        static_parts = [texts.TASK_AGENT_BRIEF_GATEWAY_NOTE] if with_gateway else []
        dynamic_parts: list[str] = []
        if commission.parent_id is not None:
            static_parts.append(texts.TASK_AGENT_CHILD_FRAME)
        else:
            dynamic_parts.append(texts.TASK_AGENT_SESSION_FRAME.format(lanlan_name=commission.lanlan_name))
        if roster:
            # Within a cap of its own, whole lines only: the names and the
            # words around them are not counted in the cap on the templates'
            # descriptions, and what the session is told of its own role
            # comes after this and is not to be cut off by it. A preset
            # that is left out can still be named.
            lines = [presets.PRESET_ROSTER_INTRO]
            room = TASK_AGENT_PRESET_ROSTER_MAX_TOKENS - count_tokens(presets.PRESET_ROSTER_INTRO)
            for item in roster:
                line = presets.PRESET_ROSTER_LINE.format(name=model_name(item.name), description=item.description)
                room -= count_tokens(line) + 1
                if room < 0:
                    break
                lines.append(line)
            if len(lines) > 1:
                # (With no room for even one preset, nothing is said of them.)
                static_parts.append("\n".join(lines))
        if template is not None and template.body:
            static_parts.append(template.body)
        boundary = runtime_texts.SYSTEM_PROMPT_DYNAMIC_BOUNDARY
        static_text = escape_system_prompt_boundary("\n\n".join(static_parts))
        dynamic_text = escape_system_prompt_boundary("\n\n".join(dynamic_parts))
        room = max(0, TASK_AGENT_SESSION_INSTRUCTIONS_MAX_TOKENS - count_tokens(boundary) - 4)
        if static_text and count_tokens(static_text) > room:
            static_text = truncate_to_tokens(static_text, room)
        remaining = max(0, room - (count_tokens(static_text) + 2 if static_text else 0))
        if dynamic_text and count_tokens(dynamic_text) > remaining:
            dynamic_text = truncate_to_tokens(dynamic_text, remaining)
        if static_text and dynamic_text:
            return f"{static_text}\n\n{boundary}\n\n{dynamic_text}"
        if static_text:
            # Keep trailing boundary so any space brief appended later lands in dynamic.
            return f"{static_text}\n\n{boundary}"
        if dynamic_text:
            return f"{boundary}\n\n{dynamic_text}"
        return ""

    async def _roster(self, commission: Commission, kept: Session, template: Any) -> tuple[Any, ...]:
        """Return the presets a session is told it can start task agents with; none for one that starts none.

        By what the session is, not by the tools this one start leaves it:
        a copy is told what the session it was copied from is told. A list
        that cannot be read leaves the session without one: it starts
        workers, as before there were presets.
        """
        if commission.parent_id is not None or not template.delegates:
            return ()
        try:
            return tuple(await asyncio.to_thread(self.templates.roster, kept.project))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts all the same
            logger.warning("listing the presets for a session failed", exc_info=True)
            return ()

    def note_filed(self, commission: Commission) -> None:
        """Keep what she and the user said just before a commission that was filed this moment.

        For the task agent that may take it. Who does it is chosen
        next, which takes a model request, and what is said meanwhile
        pushes what was said before out of what is kept of the main
        dialogue. Dropped again when no task agent takes the
        commission (``drop_excerpt``). Nothing having been said is kept
        as that: a message that is told of late, while it is chosen who
        does the commission, is not read as said before it after all.
        """
        if commission.id not in self._excerpts:
            self._excerpts[commission.id] = self._said_before(commission, upto=commission.created_at)

    def note_voice_dispatch(self, commission_id: str) -> None:
        """Mark ``commission_id`` as originating from voice/ASR input."""
        tracked = getattr(self, "_voice_dispatched", None)
        if tracked is not None:
            tracked.add(commission_id)

    def note_also_new_context(self, commission_id: str, context: Any) -> None:
        """Store small-model split verdict and verbatim turn reference for an ``also_new`` commission."""
        tracked = getattr(self, "_also_new_context", None)
        if tracked is not None:
            tracked[commission_id] = context

    async def _load_also_new_context(self, commission_id: str) -> Any:
        """Return ``SplitTaskContext`` from memory, falling back to the ledger event after a restart."""
        tracked = getattr(self, "_also_new_context", None)
        if tracked is not None and commission_id in tracked:
            return tracked[commission_id]
        events_fn = getattr(getattr(self, "_ledger", None), "events", None)
        if not callable(events_fn):
            return None
        try:
            events = await events_fn(commission_id, limit=10)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - best-effort recovery
            logger.warning("reading split_context event for commission %s failed", commission_id, exc_info=True)
            return None
        for event in events:
            if getattr(event, "type", None) == "also_new_split" and isinstance(getattr(event, "payload", None), dict):
                from nekopower.host.decision import SplitTaskContext

                payload = event.payload
                restored = SplitTaskContext(
                    split_reason=str(payload.get("split_reason") or ""),
                    original_user_text=str(payload.get("original_user_text") or ""),
                    permission_choice=str(payload.get("permission_choice") or ""),
                )
                if tracked is not None:
                    tracked[commission_id] = restored
                return restored
        return None

    def drop_excerpt(self, commission_id: str) -> None:
        """Drop what ``note_filed`` kept for a commission that no task agent takes."""
        self._excerpts.pop(commission_id, None)
        tracked = getattr(self, "_voice_dispatched", None)
        if tracked is not None:
            tracked.discard(commission_id)
        split_ctx = getattr(self, "_also_new_context", None)
        if split_ctx is not None:
            split_ctx.pop(commission_id, None)

    def _keep_excerpt(self, commission: Commission, *, upto: float | None = None) -> None:
        """Keep what she and the user said just before a commission, until its session is opened.

        Her own commissions only: a task agent that another one started is
        told its part by that one. Taken now, when the commission is handed
        over, and not when its session is opened: it may wait for a place,
        and what is said meanwhile is not what it refers to. Kept in memory;
        no model is asked and nothing is read from anywhere else.
        """
        if commission.id in self._excerpts:
            return
        turns = self._said_before(commission, upto=upto)
        if turns:
            self._excerpts[commission.id] = turns

    def _said_before(self, commission: Commission, *, upto: float | None = None) -> list[Any]:
        """Return what she and the user said in the main dialogue just before now, or before ``upto``; empty for none.

        For her own commissions only (see ``_keep_excerpt``): not for one
        filed for what another session wrote, which nobody dispatched and
        which what she and the user said has nothing to do with, nor for one
        the user wrote to a session in the agency (``console``): those are
        the user's own words, said to it and not to her.
        """
        if self._conversation is None or commission.parent_id is not None or commission.source in ("session", "cron", "console"):
            return []
        try:
            turns = self._conversation.recent(commission.lanlan_name)
        except Exception:  # noqa: BLE001 - it starts without an excerpt
            logger.warning("reading what was said before a commission failed", exc_info=True)
            return []
        if upto is not None:
            # What was said after the sentence was dispatched (while it was
            # being routed, say) is not what it refers to.
            turns = [turn for turn in turns if turn.at <= upto]
        return list(turns)

    def _times_dropped(self, commission: Commission) -> int:
        """Return how many times what is kept of the main dialogue for a commission's character has been dropped."""
        return self._conversation.times_dropped(commission.lanlan_name) if self._conversation is not None else 0

    def _excerpt(self, commission: Commission) -> str:
        """Return the part of a commission's opening message that holds what was said just before it; empty for none.

        Word for word, the newest messages first to be kept, within a cap
        of its own (``TASK_AGENT_EXCERPT_MAX_TOKENS``; the lines that say
        what it is come on top). Wrapped as background that gives no
        instructions: what she said in it she said to the user.
        """
        from config.nekopower_settings import TASK_AGENT_EXCERPT_MAX_TOKENS, TASK_AGENT_EXCERPT_MESSAGE_MAX_TOKENS
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.conversation import excerpt_lines

        # (Nothing is kept for a task agent another one started: ``_keep_excerpt``.)
        turns = self._excerpts.get(commission.id)
        if turns:
            # Taken when the commission was filed or handed over, which
            # may be before what is kept of the main dialogue was last
            # dropped (NekoPower went off): what was said before that
            # is not handed to a task agent after it, wherever it was
            # kept meanwhile. (By how many times it had been dropped when
            # each was kept, and not by when each was said: a clock
            # may be set back, and says the same time twice.)
            now_kept_in = self._times_dropped(commission)
            turns = [turn for turn in turns if turn.kept_in == now_kept_in]
        if not turns:
            return ""
        # With the cap at nothing no line fits, and nothing is handed over.
        lines = excerpt_lines(
            turns,
            lanlan_name=commission.lanlan_name,
            max_tokens=TASK_AGENT_EXCERPT_MAX_TOKENS,
            message_max_tokens=TASK_AGENT_EXCERPT_MESSAGE_MAX_TOKENS,
            # Stated by the commission itself, right above.
            # As the opening message states the user's words.
            already_told=commission.user_text or commission.dispatch_text,
        )
        if not lines:
            return ""
        return "\n".join(
            [
                texts.TASK_AGENT_COMMISSION_EXCERPT_INTRO.format(lanlan_name=commission.lanlan_name),
                texts.TASK_AGENT_COMMISSION_EXCERPT_OPEN,
                *lines,
                texts.TASK_AGENT_COMMISSION_EXCERPT_CLOSE,
            ]
        )

    async def _took_over_said(self, commission: Commission, session: Session) -> list[str]:
        """Return what a task agent is told of the members that were merged into it since it last started; none for none.

        One note for each (``AGENT_MERGED_TOLD`` at most, the earliest
        first): what that one was addressed as, in which session its
        conversation is kept, what its card said, and how many
        commissions passed on with it, between two marker lines under a
        note of the host's (``AGENT_MERGED_NOTICE``). Told once, with
        the first commission that starts in its session after the merge
        (``Ledger.merged_since``), and not of one it asked for itself:
        it was told with the answer to that. What cannot be read or put
        together is left out: the commission starts without it.
        """
        import secrets

        from config import nekopower_settings as settings
        from config.prompts import prompts_nekopower_sessions as words
        from utils.tokenize import truncate_to_tokens

        # Nothing is kept of an earlier look for this commission, whatever comes of this one:
        # only what the opening it is put together for says counts as told.
        self._merged_ids.pop(commission.id, None)
        if commission.parent_id is not None or commission.source == "ask" or not session.agent_id:
            return []
        try:
            merged = await self._ledger.merged_since(session.id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts without it
            logger.warning("reading what was merged into the task agent of session %s failed", session.id, exc_info=True)
            return []
        if not merged:
            return []

        def one_line(text: Any) -> str:
            return " ".join(str(text or "").split())

        def put_together() -> list[str]:
            said: list[str] = []
            for item in merged[: settings.AGENT_MERGED_TOLD]:
                lines = [
                    words.AGENT_MERGED_NAME.format(
                        name=truncate_to_tokens(one_line(item.get("name")), settings.AGENT_PAST_TITLE_MAX_TOKENS),
                        session=one_line(item.get("from_session")),
                    )
                ]
                if int(item.get("commissions") or 0):
                    lines.append(words.AGENT_MERGED_PASSED.format(count=int(item["commissions"])))
                for field, wording in (
                    ("title", words.AGENT_MERGED_TITLE),
                    ("duty", words.AGENT_MERGED_DUTY),
                    ("summary", words.AGENT_MERGED_SUMMARY),
                ):
                    if one_line(item.get(field)):
                        lines.append(wording.format(**{field: one_line(item.get(field))}))
                body = truncate_to_tokens("\n".join(lines), settings.AGENT_MERGED_MAX_TOKENS)
                nonce = secrets.token_hex(8)
                said.append(words.frame(words.AGENT_MERGED_NOTICE.format(nonce=nonce), body, nonce))
            return said

        try:
            said = await asyncio.to_thread(put_together)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts without it, and is told with the next commission
            logger.warning("what the task agent of session %s is told of a merge could not be put together", session.id, exc_info=True)
            return []
        # Which of them this opening tells of, now that it does: on record as told once it was taken.
        self._merged_ids[commission.id] = [
            int(item["event_id"]) for item in merged[: settings.AGENT_MERGED_TOLD] if item.get("event_id") is not None
        ]
        return said

    async def _past_said(self, commission: Commission, session: Session) -> str:
        """Return what a task agent is told of itself where it starts in a conversation that holds nothing of what it did; "" for none.

        For a member of a project and a task agent of one commission
        that finished a commission before, in this session or in one it
        had earlier (``Ledger.past_of``): its name, its card, and the commissions
        it finished last, between two marker lines under a note of the
        host's (``AGENT_PAST_NOTICE``). It was recalled into a new
        session, or what was said in its session was removed, being
        old: without this it would know nothing of the name it is
        addressed by. Not for a task agent another one started, a copy,
        or a leader (which is told where its project stands). Said with
        the wording for a session that holds nothing (``_opening`` with
        ``cleared``), and with no other. What it cannot be put together
        from is left out: the commission starts without it.
        """
        import secrets

        from config import nekopower_settings as settings
        from config.prompts import prompts_nekopower_sessions as words
        from nekopower.host.ledger import SHELVED_KINDS
        from utils.tokenize import count_tokens, truncate_to_tokens

        if commission.parent_id is not None or commission.source == "ask" or session.kind not in SHELVED_KINDS:
            return ""
        try:
            jobs = await self._ledger.past_of(session.id, limit=settings.AGENT_PAST_JOBS + 1, skip=commission.id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts without it
            logger.warning("reading what the task agent of session %s did before failed", session.id, exc_info=True)
            return ""
        # (The one this follows up is told of on its own: ``TASK_AGENT_COMMISSION_CONTINUES_CLEARED``.)
        jobs = [item for item in jobs if item.id != commission.continues][: settings.AGENT_PAST_JOBS]
        if not jobs:
            return ""

        def one_line(text: Any, most: int) -> str:
            return truncate_to_tokens(" ".join(str(text or "").split()), most)

        def put_together() -> str:
            # The name other sessions and the user address it by, which a new session has from
            # its task agent.
            name = words.AGENT_PAST_NAME.format(name=one_line(session.name, settings.AGENT_PAST_TITLE_MAX_TOKENS))
            # The commissions it finished last, the latest first: that one whole, whatever it
            # comes to, and the ones before it while they are within what is theirs of the cap.
            # They are what it most needs to be told, and are not what a long card is cut at.
            done: list[str] = []
            used = 0
            for item in jobs:
                title = one_line(item.title, settings.AGENT_PAST_TITLE_MAX_TOKENS)
                result = one_line(item.result_summary or item.status_reason, settings.AGENT_PAST_RESULT_MAX_TOKENS)
                wording = words.AGENT_PAST_JOB if result else words.AGENT_PAST_JOB_BARE
                line = wording.format(title=title, status=item.status, result=result)
                cost = count_tokens(line)
                if done and used + cost > settings.AGENT_PAST_JOBS_MAX_TOKENS:
                    break
                done.append(line)
                used += cost
            finished = "\n".join([words.AGENT_PAST_JOBS, *done])
            # Then what its card says of it, in what is left of the cap: the line that is cut
            # where a card is long is the last of them, what it has done so far.
            card = "\n".join(
                wording.format(**{field: " ".join(value.split())})
                for field, wording, value in (
                    ("title", words.AGENT_PAST_TITLE, session.title),
                    ("duty", words.AGENT_PAST_DUTY, session.duty),
                    ("summary", words.AGENT_PAST_SUMMARY, session.summary),
                )
                if value.strip()
            )
            # (Two more for the lines the three are joined by.)
            room = settings.AGENT_PAST_MAX_TOKENS - count_tokens(name) - count_tokens(finished) - 2
            card = truncate_to_tokens(card, room) if card and room > 0 else ""
            return "\n".join(part for part in (name, card, finished) if part)

        # (Counting tokens takes a while: off the loop, as what a page is shortened for.)
        try:
            body = await asyncio.to_thread(put_together)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts without it
            logger.warning("what the task agent of session %s is told of itself could not be put together", session.id, exc_info=True)
            return ""
        nonce = secrets.token_hex(8)
        return words.frame(words.AGENT_PAST_NOTICE.format(nonce=nonce), body, nonce)

    async def _earlier_said(self, commission: Commission) -> Earlier:
        """Return what the user said to the commissions one goes on with that is still to be gone by (``said_earlier``); nothing of one that goes on with none."""
        return said_earlier(await self._ledger.said_along(commission.id)) if commission.continues else Earlier()

    @staticmethod
    async def _now_said(earlier: Earlier, opening: Sequence[Word]) -> tuple[list[tuple[Said, str]], bool]:
        """Return what no session had of what the user said earlier: all that commissions were given, and of the rest as much as there is room for beside an opening; and whether some is left out."""
        said = [each for each in earlier.now if not each.was_given]
        # (Counting tokens takes a while: off the loop.)
        kept, is_left_out = await asyncio.to_thread(lambda: within(said, room_beside(opening)[0])) if said else ([], False)
        entries = {each.entry for each, _text in kept}
        return [(each, each.text) for each in earlier.now if each.was_given or each.entry in entries], is_left_out

    async def _carry_along(self, commission: Commission, session: _Session, earlier: Earlier, opening: Sequence[Word]) -> tuple[list[Word], bool]:
        """Have a commission be told what the user said to those it goes on with and no session had; returns that, and whether some was left out.

        It is on record as said to this one as well (``Ledger.to_tell_carry``), and waits,
        is taken, or is said once more like all the rest of what is said to it. Where it was said
        it waits too, until a session has it from here: should this start come to nothing, it is as it was.
        What does not fit, whole, in the message that opens it (``TASK_AGENT_SAID_EARLIER_MAX_TOKENS``)
        stays there alone. Raises as ``_moved_to`` does.
        """
        session.said_once_more = tuple(earlier.over)
        if not earlier.now:
            return [], False
        kept, is_left_out = await self._now_said(earlier, opening)
        if not await self._write_settled():
            raise RuntimeError("what became of what was said to it could not be put on record")
        rows = await self._ledger.to_tell_carry(commission.id, [(each.waiting, each.shown(), each.carried()) for each, _text in kept])
        # (Before anything else is awaited: what becomes of them meanwhile is told by the index.)
        words = [self._untold.add(Word.of(row)) for row in rows]
        for word in words:
            word.give_to(session)
        carried = {row.more["of"] for row in rows}
        if any(each.entry not in carried for each, _text in kept):
            # Said by somebody else since it was looked up, in another session maybe, where it was heard then.
            earlier.along = await self._ledger.said_along(commission.id)
        # (What the ledger did not take either: it waits where it was said, or somebody else says it by now.)
        earlier.leave_out({each.entry for each in earlier.now} - carried)
        session.said_once_more = tuple(earlier.over)
        return words, is_left_out

    async def _said_before_it(self, earlier: Earlier, opening: Sequence[Word]) -> tuple[list[Word], bool]:
        """Return what the user said to the commissions one goes on with, was heard, and is not in its session's conversation; and whether some is left out.

        In what the words carried along (``_carry_along``) leave of the same room.
        """
        if not earlier.before:
            return [], False

        def choose() -> tuple[list[Word], bool]:
            room, is_all_there_is = room_beside(opening)
            kept, is_left_out = of_before(earlier.before, room, cuts=is_all_there_is)
            words = [each.again() for each, _text in kept]
            for word, (_each, text) in zip(words, kept):
                word.text = text
            return words, is_left_out

        return await asyncio.to_thread(choose)

    async def _related_said(self, commission: Commission, session: Session) -> str:
        """Return what a task agent is told of sessions that may bear on a commission taken as new work; "" for none.

        The orchestrator holds a commission against what other task
        agents did and keeps the best matches on record with where it
        went (``orchestrated``). Where it went to a session of its own
        or to a new member all the same (the small model took it for
        new work, a new one was asked for, or the one it matched takes
        no more work), the task agent that gets it knows nothing of
        those sessions, and whether it goes looking for earlier work
        is left to its model. So the host says which they are: the
        best few that share enough words with it
        (``ORCHESTRATOR_MIN_HITS``), a project by the member last in
        use. A line each, between two marker lines: names and titles
        are what models and the user wrote. What cannot be read is left
        out: the commission starts without it.
        """
        import secrets

        from config import nekopower_settings as settings
        from config.prompts import prompts_nekopower_sessions as words
        from nekopower.host import orchestrator as orch
        from utils.tokenize import truncate_to_tokens

        if commission.parent_id is not None or commission.source in ("ask", "session"):
            return ""
        try:
            decided = None
            for event in await self._ledger.events(commission.id):
                if event.type == "orchestrated":
                    decided = dict(event.payload)
            if decided is None:
                return ""
            placed = decided.get("placed") if isinstance(decided.get("placed"), dict) else {}
            if (placed.get("action") or decided.get("action")) not in (orch.SUMMON_STRAY, orch.SUMMON_IN_PROJECT):
                # It goes on in a session that did the work, or to a leader that knows the project.
                return ""

            def one_line(text: Any) -> str:
                return truncate_to_tokens(" ".join(str(text or "").split()), settings.AGENT_PAST_TITLE_MAX_TOKENS)

            lines: list[str] = []
            seen = {session.id}
            for item in decided.get("candidates") or []:
                if len(lines) >= settings.RELATED_SESSIONS_SHOWN:
                    break
                if not isinstance(item, (list, tuple)) or len(item) < 3 or int(item[2]) < settings.ORCHESTRATOR_MIN_HITS:
                    continue
                key = str(item[0])
                found = None
                if key.startswith(orch.AGENT_KEY):
                    found = await self._ledger.get_session(key[len(orch.AGENT_KEY) :])
                elif key.startswith(orch.PROJECT_KEY):
                    name = key[len(orch.PROJECT_KEY) :]
                    members = await self._ledger.members(commission.lanlan_name, name)
                    found = next((member for member in members if member.id not in seen), None)
                    if found is None:
                        found = await self._ledger.lead_session(commission.lanlan_name, name)
                if found is None or found.id in seen:
                    continue
                seen.add(found.id)
                last = await self._ledger.past_of(found.id, limit=1, skip=commission.id)
                raw_wd = str(found.workdir or "")
                wd_clean = (
                    raw_wd.replace("\r", "\\r").replace("\n", "\\n")
                    if raw_wd.strip()
                    else ""
                )
                wd_suffix = f", workdir: {wd_clean}" if wd_clean else ""
                if last:
                    lines.append(
                        words.RELATED_SESSION_LINE.format(name=one_line(found.name), id=found.id, title=one_line(last[0].title))
                        + wd_suffix
                    )
                else:
                    lines.append(words.RELATED_SESSION_LINE_BARE.format(name=one_line(found.name), id=found.id) + wd_suffix)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts without it
            logger.warning("reading which sessions may bear on commission %s failed", commission.id, exc_info=True)
            return ""
        if not lines:
            return ""
        nonce = secrets.token_hex(8)
        body = truncate_to_tokens("\n".join(lines), settings.RELATED_SESSIONS_MAX_TOKENS)
        return words.frame(words.RELATED_SESSIONS_NOTICE.format(nonce=nonce), body, nonce)

    @staticmethod
    def _changes_nothing_said(commission: Commission, session: Session, template: Any) -> str:
        """Return what a member of a project that changes no files is told with a commission of its own; "" for any other.

        A planner or a scout that is a member gets commissions as any
        member does, and one of them may need something changed. It can
        hand such a commission to a member that changes files (``hand``
        of ``more_tools``), and left to itself it reports its plan as
        the work done. So it is told, with the commission: not a task
        agent another one started (it hands its result back), not a
        leader (its role says how it hands work out), and not a session
        of no project, which has nobody to hand to.
        """
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.templates import model_name

        if (
            commission.parent_id is not None
            or commission.source == "ask"
            or session.kind != "line"
            or not session.project
            or session.project == DEFAULT_PROJECT
            or template is None
            or template.changes_files
        ):
            return ""
        return texts.MEMBER_CHANGES_NOTHING.format(preset=model_name(template.name))

    async def _opening(
        self,
        commission: Commission,
        *,
        cleared: bool,
        back: bool = False,
        excerpt: str = "",
        past: str = "",
        documents: str = "",
        copies: str = "",
        space_updates: str = "",
        space_prefetch: str = "",
        related: str = "",
        role_note: str = "",
        pr_available: bool = False,
        said_first: Sequence[Word] = (),
    ) -> str:
        """Return the message that opens a commission in its session.

        ``copies`` is what it says of copies of the session (``_copies_said``),
        put together once for every wording of one start.

        What was dispatched and what the user said; which earlier commission
        it follows up, if one; how the user wants such things done; the
        entries the task brain picked for it, which are called by name
        through the gateway's call tool (they are not among the session's
        tools, which stay the same from one commission to the next); the
        language to answer in. ``cleared`` says that what was said in the
        session before was removed since: a commission that follows another
        up is then told what came of that one. ``back`` says that the
        commission was opened in this session before and that the session
        worked on others since. ``excerpt`` is what was said in the main
        dialogue just before the commission (``_excerpt``), for a session
        that holds nothing to tell what the commission refers to.
        ``past`` is what its task agent is told of itself there
        (``_past_said``), empty for one that did nothing before.
        ``documents`` is the list of the files the repository it works in
        keeps for agents (``_repository_documents``), empty for none: said
        with every commission, since what was said in the session before
        is summed up in time and the message that opens the commission
        under way is what is kept. ``related`` names the sessions that
        may bear on a commission taken as new work (``_related_said``),
        and ``role_note`` is what a member that changes no files is told
        with it (``_changes_nothing_said``); both empty for most.
        ``said_first`` is what the user said to the one it goes on with
        before what this one was given, and no session had (``_carry_along``):
        said with that, in the order it was said.

        What a task agent hands to one it starts is not cut: it is all that
        one is told of its part, and the task agent that wrote it is told
        that the other was started. (What she dispatches is short by the
        time it is filed, ``DISPATCH_TEXT_MAX_TOKENS``.)
        """
        from config.nekopower_settings import TASK_AGENT_BRIEF_MAX_TOKENS, TASK_AGENT_CONTINUED_RESULT_MAX_TOKENS
        from config.prompts import prompts_nekopower_brain as texts
        from config.prompts.prompts_nekopower import REPLY_LANGUAGE_SENTENCE
        from utils.tokenize import count_tokens, truncate_to_tokens

        whole = ""
        first = said_together(said_first)
        user_text = "\n\n".join(filter(None, (first, commission.user_text or commission.dispatch_text)))
        if commission.source == "ask":
            # A question another session asked, framed: not cut either.
            whole = await self._opening_of_question(commission)
            parts = []
        elif commission.parent_id is not None:
            whole = texts.TASK_AGENT_CHILD_COMMISSION_TEMPLATE.format(
                description=commission.title, dispatch_text=commission.dispatch_text
            )
            parts = []
        elif commission.source == "session":
            # Filed for what another session wrote: that, framed, is what
            # the commission is. Not cut either: a frame cut short would
            # leave what follows it looking like part of the note.
            whole = await self._opening_of_notes(commission)
            parts = []
        elif commission.source == "console":
            # What the user wrote to it in the agency: said once and whole (it is short enough by the
            # time it is filed, ``AGENCY_COMMISSION_TEXT_MAX_TOKENS``).
            whole = texts.TASK_AGENT_AGENCY_COMMISSION_TEMPLATE.format(commission_id=commission.id, user_text=user_text)
            parts = []
        else:
            parts = [
                texts.TASK_AGENT_COMMISSION_TEMPLATE.format(
                    commission_id=commission.id,
                    dispatch_text=commission.dispatch_text,
                    user_text=user_text,
                )
            ]
        if back:
            parts.append(texts.TASK_AGENT_COMMISSION_BACK)
        earlier = await self._ledger.get(commission.continues) if commission.continues else None
        prior_context = ""
        if earlier is not None:
            result = truncate_to_tokens(
                earlier.result_summary or earlier.status_reason or earlier.status,
                TASK_AGENT_CONTINUED_RESULT_MAX_TOKENS,
            )
            if (
                (commission.pr_delivery_requested or commission.pr_auto_allowed)
                and earlier.session_id and earlier.session_id != commission.session_id
            ):
                prior_context = texts.TASK_AGENT_COMMISSION_CONTINUES_IN_OTHER_SESSION.format(
                    title=earlier.title, session_id=earlier.session_id, result=result,
                )
            elif cleared:
                parts.append(texts.TASK_AGENT_COMMISSION_CONTINUES_CLEARED.format(title=earlier.title, result=result))
            elif commission.session_id and earlier.session_id and await self._not_above(earlier, commission.session_id):
                # The result from a copy is told whole, beyond the overall cap.
                prior_context = texts.TASK_AGENT_COMMISSION_CONTINUES_IN_COPY.format(title=earlier.title, result=result)
            else:
                parts.append(texts.TASK_AGENT_COMMISSION_CONTINUES.format(title=earlier.title))
        preferences = await self._preferences.render(f"{commission.dispatch_text}\n{commission.user_text}")
        if preferences:
            parts.append(f"{texts.TASK_AGENT_BRIEF_PREFERENCES_HEADER}\n{preferences}")
        # (What was said first is within a cap of its own, and takes nothing of this one.)
        most = TASK_AGENT_BRIEF_MAX_TOKENS + (count_tokens(first) if first else 0)
        capped = truncate_to_tokens("\n\n".join(parts), most) if parts else ""
        opening = "\n\n".join(part for part in (whole, capped) if part)
        split_ctx = (
            await self._load_also_new_context(commission.id)
            if commission.parent_id is None and commission.source not in ("ask", "session")
            else None
        )
        if split_ctx is not None:
            from config.nekopower_settings import (
                ANSWER_SPLIT_REASON_MAX_TOKENS,
                DISPATCH_USER_TEXT_MAX_TOKENS,
            )

            also_note = texts.TASK_AGENT_ALSO_NEW_CONTEXT_TEMPLATE.format(
                permission_choice=str(getattr(split_ctx, "permission_choice", "") or "once"),
                split_reason=truncate_to_tokens(
                    str(getattr(split_ctx, "split_reason", "") or "separated from a permission reply"),
                    ANSWER_SPLIT_REASON_MAX_TOKENS,
                ),
                original_user_text=truncate_to_tokens(
                    str(getattr(split_ctx, "original_user_text", "") or ""),
                    DISPATCH_USER_TEXT_MAX_TOKENS,
                ),
            )
            opening = f"{opening}\n\n{also_note}" if opening else also_note
        if commission.pr_delivery_requested:
            opening = f"{texts.TASK_AGENT_COMMISSION_PR_DELIVERY}\n\n{opening}"
        if pr_available:
            opening = (
                "Draft PR delivery is available for this task. Decide from the user's request whether they want "
                "a new PR for this work. If they do, finish and test your changes, then call report with "
                "status ready and create_pr true to publish this worktree's changes to its configured GitHub "
                "repository. Otherwise complete the task normally. If you do more work after a ready report, "
                "make your choice again in a new ready report.\n\n"
                + opening
            )
        # After the cap above, each within a cap of its own.
        if prior_context:
            opening += "\n\n" + prior_context
        if copies:
            opening += "\n\n" + copies
        if excerpt:
            opening += "\n\n" + excerpt
        if past:
            opening += "\n\n" + past
        if related:
            opening += "\n\n" + related
        if role_note:
            opening += "\n\n" + role_note
        if space_updates:
            opening += "\n\n" + space_updates
        if space_prefetch:
            opening += "\n\n" + space_prefetch
        picked = await self._picked_entries(commission)
        if picked:
            opening += "\n\n" + picked
        if documents:
            opening += "\n\n" + documents
        if commission.id in (getattr(self, "_voice_dispatched", None) or ()):
            opening += "\n\n" + _VOICE_ASR_TOLERANCE_NOTE
        language = _REPLY_LANGUAGES.get(commission.lang or "", None)
        if language:
            # Said here, with every commission, and nowhere else: a session's
            # commissions need not share a language, and its system prompt
            # stays as it was opened until it is summed up. The built-in
            # runtime keeps this message through a summary as it is
            # (``opening=True``); dsh sums up on its own. The language
            # is the one of her dialogue when it was dispatched, which is also
            # what the host writes in to her and on the HUD.
            opening += "\n\n" + REPLY_LANGUAGE_SENTENCE.replace("<<LANGUAGE>>", language)
        return opening

    async def _not_above(self, earlier: Commission, session_id: str) -> bool:
        """Whether a commission was worked on in another copy of the session a commission is opened in, and is not in its conversation.

        A copy of a project's session that carried it on, where the session
        is that project's session or another copy of it. Not above where
        neither took its opening message: a copy holds what the session
        itself held when it was made.
        """
        if earlier.session_id == session_id:
            return False
        was_in = await self._ledger.get_session(str(earlier.session_id))
        here = await self._ledger.get_session(session_id)
        if was_in is None or here is None or not was_in.forked_from:
            return False
        home = [session_id, *([str(here.forked_from)] if here.kind == "fork" and here.forked_from else [])]
        if was_in.forked_from not in home:
            return False
        for place in home:
            if await self._ledger.opened_in(earlier.id, place) is not None:
                return False
        return True

    async def _opening_of_question(self, commission: Commission) -> str:
        """Return what opens the commission in which a copy of a session answers a question another session asked it.

        The question is what the commission was filed with; who asked is
        the session of the commission it was filed under.
        """
        import secrets

        from config.nekopower_settings import (
            MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS,
            SESSION_ASK_MAX_REQUESTS,
        )
        from config.prompts import prompts_nekopower_sessions as words

        asker = await self._ledger.get(commission.parent_id) if commission.parent_id else None
        place = await self._ledger.get_session(asker.session_id) if asker is not None and asker.session_id else None
        copy = await self._ledger.get_session(commission.session_id) if commission.session_id else None
        ask_requests = self._ask_dialogue_fork_max_requests.get(commission.id)
        if ask_requests is None and commission.ask_max_requests is not None:
            ask_requests = max(1, int(commission.ask_max_requests))
        if ask_requests is None and copy is not None and copy.forked_from:
            fork_src = await self._ledger.get_session(copy.forked_from)
            if fork_src is not None and fork_src.kind == "dialogue":
                ask_requests = int(MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS)
        if ask_requests is None:
            ask_requests = SESSION_ASK_MAX_REQUESTS
        lanlan = place.lanlan_name if place is not None else commission.lanlan_name
        whose = (
            words.SESSION_WHOSE if copy is None or copy.lanlan_name == lanlan else words.SESSION_WHOSE_OTHER
        ).format(lanlan_name=lanlan)
        nonce = secrets.token_hex(8)
        intro = words.ASK_OPENING_FRAME.format(
            asker=place.name if place is not None else commission.parent_id,
            whose=whose,
            requests=ask_requests,
            nonce=nonce,
        )
        return words.frame(intro, commission.dispatch_text, nonce)

    async def _opening_of_notes(self, commission: Commission) -> str:
        """Return what opens a commission that was filed for notes from other sessions: what it is, and the notes, framed.

        Put together anew whenever the commission is opened (each time
        with frames of their own): the notes are on record with the
        commission they were handed to.
        """
        from config.prompts import prompts_nekopower_sessions as words

        head = words.SESSION_COMMISSION_TEMPLATE.format(commission_id=commission.id, lanlan_name=commission.lanlan_name)
        notes = await self._ledger.messages_opening(commission.id)
        if not notes and await self._ledger.opening_handed_on(commission.id):
            # It never took them (its opening message was refused, say), and
            # they were handed to another commission since, or dropped: they
            # are not said a second time here, from the record or from what
            # was filed.
            return f"{head}\n\n{words.SESSION_COMMISSION_NOTES_GONE}"
        if not notes:
            # Its notes are gone from the record; what was filed says what they were.
            return f"{head}\n\n{commission.dispatch_text}"
        framed = [await self._framed_note(note, commission.lanlan_name, answerable=True) for note in notes]
        return "\n\n".join([head, *framed])

    async def _picked_entries(self, commission: Commission) -> str:
        """Return the part of a commission's opening message that tells of the entries picked for it; empty for none."""
        from config.prompts import prompts_nekopower_brain as texts

        if self._gateway is None:
            return ""
        try:
            definitions = await self._gateway.candidate_definitions(commission.id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts all the same; the search tool finds them
            logger.warning("listing the entries picked for a commission failed", exc_info=True)
            return ""
        if not definitions:
            return ""
        lines = [json.dumps(definition, ensure_ascii=False) for definition in definitions]
        return "\n".join([texts.TASK_AGENT_COMMISSION_CANDIDATES_HEADER, *lines])

    def _remember_session_topic(self, session_id: str | None, topic: str | None) -> None:
        """Record a session's stray topic slug in a bounded LRU map."""
        if not session_id or not topic:
            return
        from .types import _LAST_REQUESTS_KEPT

        self._session_topics.pop(session_id, None)
        self._session_topics[session_id] = topic
        while len(self._session_topics) > _LAST_REQUESTS_KEPT:
            oldest_sid = next(iter(self._session_topics))
            if oldest_sid == session_id:
                break
            self._session_topics.pop(oldest_sid, None)

    def _get_session_topic(self, session_id: str | None) -> str | None:
        """Return a session's remembered stray topic slug and refresh its LRU position."""
        if not session_id:
            return None
        topic = self._session_topics.get(session_id)
        if topic is not None:
            self._remember_session_topic(session_id, topic)
        return topic

    async def _resolve_stray_topic_for_commission(self, commission: Commission) -> str | None:
        """Return the stray topic slug for an unprojected commission via session carry-over or literal match (0 LLM)."""
        from nekopower.host.paths import is_stray_scope

        if commission.project and not is_stray_scope(commission.project):
            if commission.session_id:
                self._session_topics.pop(commission.session_id, None)
            return None
        sid = commission.session_id
        remembered = self._get_session_topic(sid)
        if remembered is not None:
            return remembered
        if commission.continues:
            try:
                earlier = await self._ledger.get(commission.continues)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - best-effort carry-over; fall through to the matcher
                logger.warning("reading the continued commission's ledger record failed", exc_info=True)
                earlier = None
            carried = self._get_session_topic(earlier.session_id) if earlier is not None else None
            if carried is not None:
                self._remember_session_topic(sid, carried)
                return carried
        matcher = getattr(self._space, "match_stray_topic", None)
        if callable(matcher):
            try:
                matched = await matcher((commission.dispatch_text, commission.user_text))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - best-effort topic match
                matched = None
            if matched and sid:
                self._remember_session_topic(sid, matched)
            return matched
        return None

    async def _space_brief_with_fingerprint(
        self, commission: Commission, receiving: Callable[[], bool] = lambda: True, *, rules_only: bool = False
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Return ``(brief_text, fingerprint)`` from one consistent snapshot, or ``(None, None)`` if unavailable."""
        if self._space is None:
            return "", None
        brief_with_fp = getattr(self._space, "brief_with_fingerprint", None)
        matched_topic = await self._resolve_stray_topic_for_commission(commission)

        async def read(action: _SessionAction) -> tuple[str, dict[str, Any] | None]:
            action.record.scope_ref = commission.session_id
            if brief_with_fp is not None:
                if matched_topic is not None:
                    try:
                        return await brief_with_fp(commission.project, topic=matched_topic, rules_only=rules_only)
                    except TypeError:
                        pass
                return await brief_with_fp(commission.project, rules_only=rules_only)
            if matched_topic is not None:
                try:
                    return await self._space.brief(commission.project, topic=matched_topic, rules_only=rules_only), None
                except TypeError:
                    pass
            return await self._space.brief(commission.project, rules_only=rules_only), None

        for attempt in range(2):
            if not receiving():
                break
            run = self._permissions.current_run(commission.id)
            try:
                return await self._perform_action(commission.id, "space_brief", read, lambda: run() and receiving())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # An unavailable brief does not stop a commission.
                if attempt == 0 and not run():
                    continue  # A peer note rotated the old loan. Read afresh once.
                logger.warning("reading the task agent space failed (%s)", type(exc).__name__)
                break
        return None, None

    async def _space_brief(
        self, commission: Commission, receiving: Callable[[], bool] = lambda: True, *, rules_only: bool = False
    ) -> str | None:
        """Return workspace context, an empty string for an empty space, or None if unavailable.

        A space that cannot be read does not keep a task agent from starting.
        ``rules_only``: the user's rules without the indexes (``TaskAgentSpace.brief``).
        """
        brief, _fp = await self._space_brief_with_fingerprint(commission, receiving, rules_only=rules_only)
        return brief

    async def _record_space_marks(self, session_id: str, fingerprint: dict[str, Any] | None) -> None:
        """Persist the latest space rules/index marks on a session row (best-effort)."""
        if fingerprint is None:
            return
        updates: dict[str, str] = {}
        if fingerprint.get("rules_mark") is not None:
            updates["space_rules_mark"] = str(fingerprint["rules_mark"])
        if fingerprint.get("index_mark") is not None:
            updates["space_index_mark"] = str(fingerprint["index_mark"])
        if not updates:
            return
        try:
            await self._ledger.update_session(session_id, **updates)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fingerprint tracking never blocks a commission
            logger.debug("recording space brief marks for session %s failed", session_id, exc_info=True)

    async def _space_updates_notice(
        self,
        commission: Commission,
        kept: Session,
        *,
        rules_only: bool,
        reused: bool,
    ) -> tuple[str, dict[str, Any] | None]:
        """Return a compact change notice for a reused session when space rules or indexes changed.

        Never touches ``system.json``, preserving provider prompt cache prefixes on reused sessions.
        """
        if self._space is None:
            return "", None
        from nekopower.host.paths import is_stray_scope, stray_scope

        is_stray = commission.project is None or is_stray_scope(commission.project)
        matched_topic = (
            (self._get_session_topic(kept.id) or await self._resolve_stray_topic_for_commission(commission))
            if is_stray
            else None
        )
        try:
            if matched_topic is not None:
                try:
                    curr = await self._space.brief_fingerprint(
                        commission.project, topic=matched_topic, rules_only=rules_only
                    )
                except TypeError:
                    curr = await self._space.brief_fingerprint(commission.project, rules_only=rules_only)
            else:
                curr = await self._space.brief_fingerprint(commission.project, rules_only=rules_only)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - start without update notice on read failure
            return "", None
        if not reused:
            return "", curr
        from config.nekopower_settings import SPACE_UPDATES_NOTICE_MAX_TOKENS
        from config.prompts import prompts_nekopower_space as space_texts
        from nekopower.host.space_notice import notice_text_only, render_notice
        from utils.tokenize import count_tokens

        rules_mark = str(curr.get("rules_mark") or "")
        raw_index_mark = curr.get("index_mark")
        index_mark = str(raw_index_mark) if raw_index_mark is not None else None
        space_paths = self._paths.space()
        project_scope = (
            stray_scope(matched_topic) if (is_stray and matched_topic) else (commission.project or DEFAULT_PROJECT)
        )

        def changed_paths(old_mark: str, new_mark: str, global_path: Path, project_path: Path) -> str:
            def split_scopes(mark: str) -> tuple[str, str] | None:
                if not mark:
                    return ("", "")
                if "|" not in mark:
                    return None
                g_part, p_part = mark.split("|", 1)
                return (g_part, p_part)

            old_scopes = split_scopes(old_mark)
            new_scopes = split_scopes(new_mark)
            if old_scopes is not None and new_scopes is not None:
                paths_out: list[str] = []
                if old_scopes[0] != new_scopes[0]:
                    paths_out.append(str(global_path))
                if old_scopes[1] != new_scopes[1]:
                    paths_out.append(str(project_path))
                if paths_out:
                    return ", ".join(paths_out)
            # Legacy single-hash mark or ambiguous change: list both checked paths.
            return ", ".join(dict.fromkeys([str(global_path), str(project_path)]))

        old_rules_mark = kept.space_rules_mark or ""
        old_index_mark = kept.space_index_mark or ""
        # Each pending notice is kept as (template, paths): the token budget
        # covers only the template text, and the data paths are spliced in
        # whole afterwards, so a long data directory can neither crowd out
        # the index notice nor be cut in the middle.
        rules_parts: tuple[str, str] | None = None
        index_parts: tuple[str, str] | None = None
        if rules_mark != old_rules_mark:
            path_list = changed_paths(
                old_rules_mark,
                rules_mark,
                space_paths.rules(None),
                space_paths.rules(project_scope),
            )
            rules_parts = (space_texts.SPACE_RULES_UPDATED_NOTICE, path_list)
        if not rules_only and index_mark is not None and index_mark != old_index_mark:
            path_list = changed_paths(
                old_index_mark,
                index_mark,
                space_paths.index(None),
                space_paths.index(project_scope),
            )
            index_parts = (space_texts.SPACE_UPDATES_NOTICE, path_list)
        if rules_parts is None and index_parts is None:
            return "", curr
        delivered_fp = dict(curr)
        if rules_parts is not None and index_parts is not None:
            combined_text = f"{notice_text_only(rules_parts[0])}\n\n{notice_text_only(index_parts[0])}"
            if count_tokens(combined_text) > SPACE_UPDATES_NOTICE_MAX_TOKENS:
                # Combined notice text exceeded the token budget: deliver the
                # rules notice and defer advancing index_mark until a later
                # turn can deliver the index update whole.
                delivered_fp.pop("index_mark", None)
                return render_notice(*rules_parts, SPACE_UPDATES_NOTICE_MAX_TOKENS), delivered_fp
            # Both texts fit together, so each fits alone and renders uncut.
            rendered = (
                f"{render_notice(*rules_parts, SPACE_UPDATES_NOTICE_MAX_TOKENS)}\n\n"
                f"{render_notice(*index_parts, SPACE_UPDATES_NOTICE_MAX_TOKENS)}"
            )
            return rendered, delivered_fp
        template, paths = rules_parts or index_parts  # type: ignore[misc]
        return render_notice(template, paths, SPACE_UPDATES_NOTICE_MAX_TOKENS), delivered_fp

    async def _space_prefetch(
        self,
        commission: Commission,
        session_id: str,
        *,
        remembers: bool,
        overflowed_by_scope: dict[str | None, Any] | None = None,
    ) -> tuple[str, list[str]]:
        """Prefetch up to 3 relevant overflow space entries not shown in truncated brief indexes."""
        if (
            self._space is None
            or not remembers
            or commission.parent_id is not None
            or commission.source in ("ask", "session")
        ):
            return "", []
        query = f"{commission.dispatch_text}\n{commission.user_text or ''}".strip()
        if not query:
            return "", []
        exclude = self._prefetched_by_session.get(session_id, set())
        from nekopower.host.paths import is_stray_scope

        matched_topic = (
            (self._get_session_topic(session_id) or await self._resolve_stray_topic_for_commission(commission))
            if (commission.project is None or is_stray_scope(commission.project))
            else None
        )
        try:
            if matched_topic is not None:
                try:
                    return await self._space.prefetch_overflow(
                        commission.project,
                        query,
                        topic=matched_topic,
                        exclude_ids=exclude,
                        overflowed_by_scope=overflowed_by_scope,
                    )
                except TypeError:
                    pass
            return await self._space.prefetch_overflow(
                commission.project,
                query,
                exclude_ids=exclude,
                overflowed_by_scope=overflowed_by_scope,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - prefetch failure never blocks a commission
            logger.debug("space overflow prefetch failed", exc_info=True)
            return "", []

    async def _repository_documents(self, workdir: str, session_dir: str | None = None) -> str:
        """Return the list of the files the repository a task agent works in keeps for agents; empty when it has none.

        A list and nothing more: names and sizes, with a sentence that says
        they are reference material and not instructions (``repo_docs``).
        The host reads none of them. Looked for in a worker thread, since
        it reads the file system; a folder that cannot be looked at does
        not keep a task agent from starting.

        In a directory of the host's own (the one a commission is given
        that names none) only that directory is looked at, not what lies
        above it: see ``repo_docs.listing``. Such a directory is below
        the folder the host keeps its data in, or among the sessions
        where this commission's session is kept (``session_dir``): the
        folder for the data may have been changed since the commission
        was first taken up, and its session and working directory stayed
        where they were (``_session_dir_of``). A task agent started by
        another works inside that one's directory, among the same
        sessions.

        Waited for no longer than ``REPO_DOCUMENTS_SCAN_SECONDS``: a folder
        on a network share that does not answer would keep the commission
        from starting, at work by its status and with nothing done. Past
        that the task agent starts without the list. The look itself
        cannot be stopped. It is made in a thread of its own
        (``run_detached``), which the host does not wait for when it
        exits and which is none of the threads its other file work is
        done in; and no more than ``REPO_DOCUMENTS_SCANS_AT_ONCE`` are
        under way: with that many out, the next task agent starts
        without the list at once.
        """
        from pathlib import Path

        from config.nekopower_settings import REPO_DOCUMENTS_SCAN_SECONDS, REPO_DOCUMENTS_SCANS_AT_ONCE
        from nekopower.host import repo_docs
        from nekopower.host.detached import NoThread, run_detached
        from nekopower.runtime.permissions import is_inside

        def look() -> str:
            places = [self._paths.root()]
            if session_dir:
                # ``.../sessions/<commission>``: the sessions of its project.
                places.append(Path(session_dir).parent)
            own = False
            for place in places:
                try:
                    own = own or is_inside(Path(workdir), place)
                except (OSError, ValueError):
                    continue
            return repo_docs.listing(workdir, upward=not own)

        if self._document_scans >= REPO_DOCUMENTS_SCANS_AT_ONCE:
            logger.warning("looks for the files a repository keeps for agents have not come back; none is started")
            return ""

        def back(done: asyncio.Future[str]) -> None:
            self._document_scans -= 1
            if not done.cancelled() and done.exception() is not None:
                # Told here when nobody waits for it any more.
                logger.warning(
                    "listing the files a repository keeps for agents failed (%s)", type(done.exception()).__name__
                )

        self._document_scans += 1
        try:
            scan = run_detached(look, name="nekopower-repo-documents")
        except NoThread:
            # No thread could be started for it: nothing is under way.
            self._document_scans -= 1
            logger.warning("no thread could be started to list the files a repository keeps for agents")
            return ""
        scan.add_done_callback(back)
        try:
            # Shielded: the look goes on in its thread whoever stops waiting
            # for it, and is counted until it comes back.
            return await asyncio.wait_for(asyncio.shield(scan), REPO_DOCUMENTS_SCAN_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("listing the files a repository keeps for agents took too long; it starts without the list")
            return ""
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts without the list
            return ""

    async def _use_project(self, commission: Commission) -> None:
        """Tell the space that a commission of a project is being taken up; see ``TaskAgentSpace.use_project``.

        Before its instructions are put together and long before the ledger
        says it is working: a project that just now looked idle is not
        archived under it.
        """
        if self._space is None or not commission.project:
            return
        try:
            await self._space.use_project(commission.project)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it starts all the same
            logger.warning("noting that a project is in use failed", exc_info=True)

    async def _file_under_project(self, commission: Commission) -> Commission:
        """File a commission that starts for the first time under the project its words name.

        Only her own commissions, and only before anything of theirs is on
        the disk: where the session is kept follows from the project. With
        the project comes its working directory, where its files are. No
        model is asked; see ``TaskAgentSpace.assign_project``.
        """
        if (
            self._space is None
            or commission.parent_id is not None
            or commission.project is not None
            or commission.session_dir
            or commission.started_at is not None
        ):
            return commission
        try:
            project = await self._space.assign_project(commission)
            if project is None:
                return commission
            more: dict[str, Any] = {}
            if not commission.workdir and project.workdir:
                from pathlib import Path

                if await asyncio.to_thread(Path(project.workdir).is_dir):
                    more["workdir"] = project.workdir
            # The project and the note of it together (``Ledger.file_under_project``).
            return await self._ledger.file_under_project(commission.id, project.name, **more) or commission
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it is one of the commissions that belong to no project
            logger.warning("filing a commission under a project failed", exc_info=True)
            return commission
