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


"""Runtime event dispatch, doing-status updates, completion/error handling, and parent wakeups.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from collections.abc import (
    Awaitable,
    Callable,
    Sequence,
)
from pathlib import Path
from typing import Any

from nekopower.host.ledger import (
    ACTIVE_STATUSES,
    ENDED_STATUSES,
    SESSION_ROWS_PREFIX,
    Commission,
    Transition,
    extract_capability_target,
)
from nekopower.host.reports import CHANNEL_TASK_AGENT
from nekopower.host.runtimes import ACCOUNT_REFUSALS, RuntimeUnavailable, Said
from nekopower.runtime_drivers import AccountRefused, accounts_of
from .lifecycle import (
    ActiveSetFence,
    RefCountFence,
)
from .types import (
    logger,
    _SHUT_DOWN_REASON,
    _QUIET_FAILURES,
    _USAGE_REASON,
    _WORK_REASON,
    _STILL_WORKING,
    _REPORT_TO_STATUS,
    _STATUS_TO_REPORT,
    _Session,
    _number,
    _numbers,
    _reached,
    _ends_kept,
    _not_refused,
    _refused_answer,
    _refusal,
    _Handed,
    _Unsaid,
    _Found,
    _NonHumanNote,
    _shows_work_taken,
    _shows_run_at_work,
    _ENDS_A_THOUGHT,
)


class RuntimeEventsMixin:
    # -- events -----------------------------------------------------------

    async def _flush(self, session: _Session, *, ending: bool = True) -> None:
        """Write buffered text and tool output as event rows.

        ``ending``: what the session puts out next is no text, so the reply
        it was saying is over (``_Session.reply_id``).
        """
        from config.nekopower_settings import TASK_AGENT_EVENT_TEXT_MAX_CHARS
        from nekopower.host.journal.text import units

        rows: list[tuple[str, dict[str, Any]]] = []
        if session.text:
            text = "".join(session.text)
            session.text.clear()
            session.text_size = 0
            for start in range(0, len(text), TASK_AGENT_EVENT_TEXT_MAX_CHARS):
                rows.append(("text", {"text": text[start : start + TASK_AGENT_EVENT_TEXT_MAX_CHARS]}))
        outputs: list[tuple[str, str, bool]] = []
        for call_id, parts in session.updates.items():
            text = "".join(parts)
            # Of long output the end is what shows where the tool stands.
            shown = text[-TASK_AGENT_EVENT_TEXT_MAX_CHARS:]
            # Where what is kept stands in all the call put out so far (for the journal).
            before = session.output_sizes.get(call_id, 0)
            whole = units(text)
            session.output_sizes[call_id] = before + whole
            session.output_pending.pop(call_id, None)
            # Whether this piece goes into the whole as well: said in the row, which the journal
            # goes by (one piece left out, and the whole is not whole any more).
            kept = session.call_seqs.get(call_id) is not None and await self._may_keep(session, text)
            rows.append(
                (
                    "tool_update",
                    {
                        "tool_call_id": call_id,
                        "tool_name": session.update_names.get(call_id, ""),
                        "text": shown,
                        "offset": before + whole - units(shown),
                        "kept": kept,
                        # How much came before it: a piece whose row could not be written is missed by this.
                        "_after": before,
                    },
                )
            )
            if kept:
                # Whether it opens the whole: one that does not is added only where what came before it is.
                outputs.append((call_id, text, before == 0))
        session.updates.clear()
        session.update_names.clear()
        if ending:
            session.reply_id = None
        if rows:
            try:
                await self._ledger.append_events(session.commission_id, rows)
            except (Exception, asyncio.CancelledError):
                self._forgo_wholes(session, [text for _call_id, text, _opens in outputs])
                raise
        for call_id, text, opens in outputs:
            directory = await self._journal_dir(session)
            if directory is not None:
                self.journal_texts.put(
                    directory, session.commission_id, session.call_seqs[call_id], "output", text, append=True, opens=opens
                )

    # -- the journal of the session (``nekopower.host.journal``) ------------
    #
    # Rows only the journal reads (``JOURNAL_ONLY_EVENT_TYPES``), and the whole of what a row keeps
    # a piece of. None of it is ever given to a model, and none of it may hold up a runtime's events:
    # a row that cannot be written leaves the journal without it.

    async def _journal_row(self, session: _Session, kind: str, payload: dict[str, Any]) -> int | None:
        """Write a row only the journal reads; its sequence number, None where it could not be written."""
        try:
            return await self._ledger.append_event(session.commission_id, kind, payload)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the journal goes without it
            logger.warning("a row of the journal (%s) could not be written", kind, exc_info=True)
            return None

    async def _begin_turn(self, session: _Session) -> None:
        """Begin a turn of the journal, where none is under way."""
        if session.turn_id is None:
            begun = await self._journal_row(session, "turn_start", {})
            if begun is not None:
                session.turn_id = f"{session.commission_id}/{begun}"

    def _journal_delta(self, session: _Session, entry: str, kind: str, offset: int, text: str) -> None:
        """Tell whoever shows the journal a piece of text as it is said; it is on record once its row is."""
        hub = self.journal_hub
        if hub is None or not text or not session.session_id:
            return
        hub.delta(
            {
                "session": session.session_id, "entry": entry, "type": kind, "turn": session.turn_id,
                "commission": session.commission_id, "offset": offset, "text": text,
            }
        )

    async def _journal_dir(self, session: _Session) -> Any:
        """Return where the session is kept, as the whole of a text is kept there; None where that cannot be told."""
        known = self._journal_dirs.get(session.session_id)
        if known is not None:
            return known or None
        found: Any = None
        try:
            row = await self._ledger.get_session(session.session_id)
            if row is not None:
                found = await asyncio.to_thread(self.session_dir_of, row)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - kept as a preview only
            logger.warning("where a session is kept could not be told; long texts of it keep a preview only", exc_info=True)
            # Not taken for an answer: asked again with the next long text.
            return None
        self._journal_dirs[session.session_id] = found or ""
        return found or None

    async def _may_keep(self, session: _Session, text: str) -> bool:
        directory = await self._journal_dir(session)
        return directory is not None and await self.journal_texts.keeps(directory, text)

    def _forgo_wholes(self, session: _Session, texts: list[str]) -> None:
        """Give back what was taken (``_may_keep``) for texts that are not written after all."""
        directory = self._journal_dirs.get(session.session_id)
        if directory:
            for text in texts:
                self.journal_texts.forgo(directory, text)

    @staticmethod
    def _journal_view(event: dict[str, Any], payload: dict[str, Any]) -> None:
        """Put in the row of a call what the journal shows of it (``_subject``, ``_detail``, ``_steps`` of a list)."""
        from nekopower.host.journal import kinds

        name = str(event.get("tool_name") or "")
        kind = kinds.tool_kind(name, event.get("tool_kind"))
        args = kinds.arguments(event.get("args"))
        capability = payload.get("capability_target")
        subject = kinds.subject_of(kind, args, title=event.get("title"), capability=capability)
        if subject:
            payload["_subject"] = subject
        detail = kinds.detail_of(kind, args, capability=capability)
        if detail:
            payload["_detail"] = detail
        todos = args.get("todos")
        if name == "todo_write" and isinstance(todos, list):
            payload["_steps"] = [
                {
                    "text": str(item.get("content") or item.get("text") or "")[:1000],
                    "status": item.get("status") if item.get("status") in ("pending", "in_progress", "completed") else "pending",
                }
                for item in todos[:200]
                if isinstance(item, dict)
            ]

    async def _end_thought(self, session: _Session) -> None:
        """Put the thought the session was having on record as over: its beginning, and the whole where it is long."""
        from nekopower.host.journal.entries import PREVIEW_UNITS
        from nekopower.host.journal.text import head, units

        if session.thought_seq is None:
            return
        seq, whole = session.thought_seq, "".join(session.thought)
        session.thought_seq, session.thought = None, []
        shown = head(whole, PREVIEW_UNITS)
        size = units(whole)
        kept = size > units(shown) and await self._may_keep(session, whole)
        try:
            written = await self._journal_row(session, "thinking_end", {"of": seq, "text": shown, "size": size, "full": bool(kept)})
        except asyncio.CancelledError:
            if kept:
                self._forgo_wholes(session, [whole])
            raise
        if not kept:
            return
        if written is None:
            # Its row is not on record: nothing reads the whole, which is not kept.
            self._forgo_wholes(session, [whole])
            return
        self.journal_texts.put(await self._journal_dir(session), session.commission_id, seq, "text", whole)

    async def _journal_wholes(self, session: _Session, kind: str, event: dict[str, Any], payload: dict[str, Any]) -> list[tuple[str, str]]:
        """Mark in the row of a call what of it is kept whole, and return that: ``(field, text)``."""
        from config.nekopower_settings import TASK_AGENT_EVENT_TEXT_MAX_CHARS
        from nekopower.host.journal import kinds
        from nekopower.host.journal.entries import PREVIEW_UNITS
        from nekopower.host.journal.text import tail, units

        wholes: list[tuple[str, str]] = []
        # Kept whole wherever its preview is cut: by what a page counts, or by what a row keeps.
        if kind == "tool_start":
            args = event.get("args")
            text = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False, default=str)
            cut = len(text) > TASK_AGENT_EVENT_TEXT_MAX_CHARS or units(text) > PREVIEW_UNITS
            if len(text) > TASK_AGENT_EVENT_TEXT_MAX_CHARS:
                # The row keeps a cut of them, which reads as no arguments: what the call is about is
                # worked out now, while they are whole, and kept beside it.
                self._journal_view(event, payload)
            if cut and await self._may_keep(session, text):
                wholes.append(("args", text))
        elif kind == "tool_end":
            text = str(event.get("text") or "")
            if len(text) > TASK_AGENT_EVENT_TEXT_MAX_CHARS or units(text) > PREVIEW_UNITS:
                if kinds.tool_kind(str(event.get("tool_name") or ""), event.get("tool_kind")) == "shell":
                    # Of a command, what shows how it went is how its output ends.
                    payload["_tail"] = tail(text, PREVIEW_UNITS)
                if await self._may_keep(session, text):
                    wholes.append(("result", text))
        if wholes:
            payload["_full"] = {field: units(text) for field, text in wholes}
        return wholes

    @staticmethod
    def _compact(event: dict[str, Any]) -> dict[str, Any]:
        """Return the event without ids the row already has, long strings cut."""
        from config.nekopower_settings import TASK_AGENT_EVENT_TEXT_MAX_CHARS

        compact: dict[str, Any] = {}
        if event.get("type") == "tool_start" and str(event.get("tool_name") or "") == "capability_call":
            cap_target = extract_capability_target(event.get("args"))
            if cap_target:
                compact["capability_target"] = cap_target[:256]
        for key, value in event.items():
            if key in ("type", "session_id", "_taint_tracked"):
                continue
            if key == "steps" and isinstance(value, list):
                # A runtime's plan, step by step: each step cut, the list kept a list.
                compact[key] = [
                    {**item, "text": item["text"][:1000]} if isinstance(item, dict) and isinstance(item.get("text"), str) else item
                    for item in value[:200]
                ]
                continue
            if key == "files" and isinstance(value, list):
                # What a call changed, file by file: each difference cut, the list kept a list.
                compact[key] = [
                    {**item, "patch": item["patch"][:TASK_AGENT_EVENT_TEXT_MAX_CHARS]}
                    if isinstance(item, dict) and isinstance(item.get("patch"), str)
                    else item
                    for item in value[:200]
                ]
                continue
            if isinstance(value, (dict, list)):
                dumped = json.dumps(value, ensure_ascii=False, default=str)
                if len(dumped) > TASK_AGENT_EVENT_TEXT_MAX_CHARS:
                    value = dumped[:TASK_AGENT_EVENT_TEXT_MAX_CHARS] + "…"
            elif isinstance(value, str) and len(value) > TASK_AGENT_EVENT_TEXT_MAX_CHARS:
                value = value[:TASK_AGENT_EVENT_TEXT_MAX_CHARS] + "…"
            compact[key] = value
        return compact

    async def _handle(self, event: dict[str, Any]) -> None:
        from config.nekopower_settings import TASK_AGENT_EVENT_TEXT_MAX_CHARS

        kind = event.get("type")
        spoken_of = str(event.get("session_id") or "")
        if kind == "ephemeral_answer":
            ask_id = str(event.get("ask_id") or "")
            if event.get("error") and not event.get("cancelled") and event.get("model_attempted"):
                eph_session = next(
                    (item for item in self._sessions.values() if item.session_id == spoken_of),
                    None,
                )
                eph_model = str(event.get("error_model") or "")
                if not eph_model and eph_session is not None and eph_session.model is not None and len(eph_session.model) >= 2:
                    eph_model = str(eph_session.model[1] or "")
                self._record_token_tracker_error(
                    model=eph_model or "task_agent",
                    call_type="task_agent_ephemeral",
                )
            waiter = self._ephemeral_waiters.pop(ask_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(event)
            return
        if kind == "error" and event.get("command") == "ask_ephemeral":
            ask_id = str(event.get("ask_id") or "")
            waiter = self._ephemeral_waiters.pop(ask_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(
                    {
                        "ask_id": ask_id,
                        "answer": "",
                        "needs_disk": False,
                        "cancelled": False,
                        "error": str(event.get("message") or "ask_ephemeral rejected by runtime"),
                    }
                )
            return
        forking = self._forks.get(spoken_of)
        if forking is not None and (kind == "forked" or (kind == "error" and event.get("command") == "fork")):
            # The runtime's word on a session it was asked to make from another.
            if not forking.done():
                forking.set_result(event)
            return
        given_up = self._forks_given_up.get(spoken_of)
        if given_up is not None and (kind == "forked" or (kind == "error" and event.get("command") == "fork")):
            # Its making was no longer waited for, and the runtime is
            # through with it now: what it wrote is on no record, and
            # nothing would ever come by it to remove it.
            # Whichever it said: a copy that failed may have left what
            # it could not remove itself. And what cannot be removed now
            # either is still this host's to remove (``_remove_fork_dir``).
            # Among what shutting down waits for before it is taken off
            # the list of what shutting down removes: the host may be
            # shutting down this moment, and would be gone, with the
            # copy on neither, before it is removed. Not waited for
            # here: what the runtimes say next (what a request used,
            # among it) is not held up by a directory that is slow to
            # go, or tried again.
            self._remove_fork_dir_soon(spoken_of, given_up)
            del self._forks_given_up[spoken_of]
            return
        service = self._service.get(spoken_of)
        if service is not None:
            # Of a session the host has open by itself: no commission's.
            # Record service usage right on the event pump so ``_caught_up()``
            # waits for token metering before any subsequent ``_cb_budget`` probe.
            if kind == "usage":
                svc_meta = getattr(self, "_service_free", {}).get(spoken_of)
                if svc_meta is not None:
                    svc_free, svc_fb_free, svc_usage_key = svc_meta
                    is_fb = bool(event.get("fallback"))
                    uses_free = svc_fb_free if is_fb else svc_free
                    tracker_meta = getattr(self, "_service_tracker_meta", {}).get(spoken_of)
                    if tracker_meta is not None:
                        svc_primary_model, svc_fallback_model, svc_call_type = tracker_meta
                        svc_model_name = (
                            svc_fallback_model if is_fb and svc_fallback_model else svc_primary_model
                        )
                    else:
                        svc_model_name, svc_call_type = "", "task_agent_precompact"
                    await self._record_service_usage(
                        spoken_of,
                        event,
                        free=uses_free,
                        usage_key=svc_usage_key,
                        model_name=svc_model_name,
                        call_type=svc_call_type,
                    )
                    return
            if kind == "model_fallback":
                tracker_meta = getattr(self, "_service_tracker_meta", {}).get(spoken_of)
                if tracker_meta is not None:
                    svc_primary_model, _svc_fallback_model, svc_call_type = tracker_meta
                else:
                    svc_primary_model, svc_call_type = "", "task_agent_precompact"
                fallback_from = str(event.get("from_model") or svc_primary_model or "task_agent")
                self._record_token_tracker_error(model=fallback_from, call_type=svc_call_type)
                logger.warning(
                    "task agent service %s fell back from %s to %s (reason=%s, status=%s)",
                    spoken_of,
                    event.get("from_model"),
                    event.get("to_model"),
                    event.get("reason") or "unknown",
                    event.get("status_code"),
                )
                return
            if kind == "model_error":
                tracker_meta = getattr(self, "_service_tracker_meta", {}).get(spoken_of)
                if tracker_meta is not None:
                    svc_primary_model, _svc_fallback_model, svc_call_type = tracker_meta
                else:
                    svc_primary_model, svc_call_type = "", "task_agent_precompact"
                err_model = str(event.get("model") or svc_primary_model or "task_agent")
                self._record_token_tracker_error(model=err_model, call_type=svc_call_type)
                return
            service.put_nowait(event)
            return
        # A runtime speaks of sessions; what it says is about the commission
        # that holds the session.
        session = self._sessions.get(self._held_by.get(spoken_of, ""))
        if session is None:
            # Process-level messages, and events of sessions already released.
            return
        if kind in ("context", "work"):
            # For the board, and for what limits the work (``_work_so_far``). Put down before anything else
            # looks at it: it is nothing the run says, and no sign that it is at work or took what it was sent.
            # Each says how it stands in all: one that cannot be written is made up for by the next that comes.
            told = {key: value for key, value in self._compact(event).items() if key != "seq" and value is not None}
            # How full its context is is of the session, whichever commission it is at: among the rows of its own.
            of = session.commission_id if kind == "work" else f"{SESSION_ROWS_PREFIX}{session.session_id}"
            try:
                # Tried again a few times: it is not told anew before it changes, and the session may be over with it.
                await self._looked(
                    lambda: self._ledger.append_event(of, str(kind), told), what=f"to put down what a runtime told of itself ({kind})",
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - what was told before stands; what comes next is acted on all the same
                logger.warning("what a runtime told of commission %s (%s) could not be put down", session.commission_id, kind, exc_info=True)
            return
        if kind == "retrying":
            # For a page alone. It is no sign either that the run is at work or took what it was sent; but it is
            # under way, and what was begun is over: whatever comes next has a row of its own after this one.
            await self._end_thought(session)
            await self._flush(session)
            await self._begin_turn(session)
            await self._journal_row(session, "retrying", {})
            return
        if kind in ("text", "thinking", "tool_start", "usage", "ended", "error") and not (
            kind == "error" and event.get("command") == "start" and session.refused_runtime
        ):
            session.first_output.set()
        refused: list[int] = []
        refused_answer = None
        if kind == "ended":
            # In hand from here on, before anything is awaited (the first
            # of the writes below may be the one that does not answer):
            # see ``_Session.ending``.
            session.ending = event
            reached = _reached(event)
            if reached is not None:
                # What the agent was handed and no ``taken`` was said of may be in its
                # conversation all the same: a session that holds what came from outside is
                # known as one. As with ``taken``, before anything is awaited.
                self._commit_pending_input_taint(session.commission_id, reached)
        elif kind == "error":
            # Out of the count from here on, likewise: stopped at a write
            # below as the host shuts down, what the runtime says next to
            # be taken would be taken for the text it refused.
            if event.get("command") in ("prompt", "steer", "follow_up", "redirect") and session.sent > 0:
                serial = _number(event.get("serial"))
                refused_num = session.numbered.get(serial) if serial is not None else session.sent
                if refused_num is not None:
                    self._withdraw_pending_space(session.commission_id, refused_num)
            refused_answer = _refused_answer(session, event)
            refused = _refusal(session, event)
            if refused_answer is not None:
                self._settle_call_soon(refused_answer[0], "failed")
            self._copies_dropped(session)
        if kind in ("tool_start", "tool_end") and not event.get("_taint_tracked"):
            self._track_external_taint(event)
        if kind == "tool_start":
            tool_name = str(event.get("tool_name") or "")
            raw_args = event.get("args")
            if tool_name == "monitor" or (
                tool_name in ("bash", "pwsh")
                and isinstance(raw_args, dict)
                and raw_args.get("run_in_background") is True
            ):
                # Mark at least one live background job/monitor mid-turn so idle
                # waiting_user unload cannot tear down the session before EndedEvent.
                session.waking_jobs = max(session.waking_jobs, 1)
            if tool_name == "read" and isinstance(raw_args, dict):
                raw_path = raw_args.get("file_path") or raw_args.get("path")
                if isinstance(raw_path, str) and raw_path.strip().lower().endswith(".md"):
                    call_id = str(event.get("tool_call_id") or "")
                    self._pending_space_reads.setdefault(session.commission_id, {})[call_id] = raw_path.strip()
        if kind == "tool_end":
            tool_name = str(event.get("tool_name") or "")
            if tool_name == "read" and self._space is not None:
                pending_reads = self._pending_space_reads.get(session.commission_id)
                call_id = str(event.get("tool_call_id") or "")
                raw_read_path = pending_reads.pop(call_id, None) if pending_reads is not None else None
                if pending_reads is not None and not pending_reads:
                    self._pending_space_reads.pop(session.commission_id, None)
                if raw_read_path is not None:
                    auth_paths = self._authorized_space_reads.get(session.commission_id)
                    resolved_read_path: str | None = None
                    expected_read_token: Any = None
                    matched_auth = False
                    resolved_raw_path: str = raw_read_path
                    if not os.path.isabs(raw_read_path):
                        workdir = self._session_workdirs.get(session.commission_id)
                        if workdir:
                            resolved_raw_path = os.path.join(workdir, raw_read_path)
                    if auth_paths:
                        raw_norm = os.path.normcase(os.path.normpath(resolved_raw_path))
                        matched_idx: int | None = None
                        if call_id:
                            for idx, cand in enumerate(auth_paths):
                                if isinstance(cand, tuple) and len(cand) >= 3 and cand[2] == call_id:
                                    matched_idx = idx
                                    break
                        if matched_idx is None:
                            for idx, cand in enumerate(auth_paths):
                                if isinstance(cand, tuple) and len(cand) >= 3 and cand[2]:
                                    continue
                                cand_path = cand[0] if isinstance(cand, tuple) else cand
                                if os.path.normcase(os.path.normpath(cand_path)) == raw_norm:
                                    matched_idx = idx
                                    break
                        if matched_idx is not None:
                            cand = auth_paths.pop(matched_idx)
                            if isinstance(cand, tuple):
                                resolved_read_path = cand[0]
                                expected_read_token = cand[1]
                            else:
                                resolved_read_path = cand
                                expected_read_token = None
                            matched_auth = True
                        if not auth_paths:
                            self._authorized_space_reads.pop(session.commission_id, None)
                    if not event.get("is_error") and not self._closed:
                        # If space-read authorization ran but read_token() failed to capture an
                        # entry identity, skip recording telemetry rather than writing unverified stats.
                        if matched_auth and expected_read_token is None:
                            candidate_path = ""
                        else:
                            candidate_path = resolved_read_path or resolved_raw_path
                        if candidate_path:
                            read_task = self._spawn(
                                self._record_space_read(candidate_path, session.commission_id, expected_read_token)
                            )
                            self._space_read_tasks.add(read_task)
                            read_task.add_done_callback(self._space_read_tasks.discard)
            if session.control_calls:
                self._finish_control_event(session, event)
        if session.untaken_answer is not None and _shows_work_taken(event, session.sent):
            session.untaken_answer = None
        if kind == "taken":
            taken_num = _number(event.get("inputs"))
            if taken_num is not None:
                if taken_num > session.taken:
                    session.taken = taken_num
                session.carried = []
                # Commit confirmed input taint synchronously before any await inside
                # ``_on_taken`` so cancellation during shutdown cannot drop it.
                self._commit_pending_input_taint(session.commission_id, taken_num)
                repair = self._pr_repair_prompt_taken(session, taken_num)
                if repair is not None:
                    await self._record_pr_repair_delivery(repair)
            await self._on_taken(session, event)
            if taken_num is not None:
                await self._note_space_delivered(session, number=taken_num)
            return
        # A dsh device-view acknowledgement comes from a model step for this
        # commission. It can precede usage on a long opening prompt. Idle
        # maintenance and a built-in snapshot catch-up do not acknowledge input.
        working = _shows_run_at_work(event) or (
            kind == "compacted" and session.sent > 0
            and self._runtimes.capabilities(session.runtime_name).compaction_is_activity
        )
        if kind != "ended" and working:
            # A run is under way, also one the session began by itself (a
            # background job of its own finished).
            session.idle = False
        at_work = session.sent > 0 and working
        if session.carries_on_for is not None:
            # Before anything is written: a write that fails below would
            # leave a call that hands the commission back unnoticed.
            self._watch_copy(session, event)
        if kind in _ENDS_A_THOUGHT and kind != "thinking":
            # The session puts out something else: the thought it was having is over.
            await self._end_thought(session)
        if working and not event.get("ephemeral"):
            # The first sign of a run at work: a turn of the journal begins (before its opening is noted).
            # Not what a side question used (``ask_ephemeral``): that is no run of its work.
            await self._begin_turn(session)
        if at_work:
            if kind in ("tool_start", "tool_update", "tool_end", "report", "ended"):
                session.carried = []
            if session.session_id in self._copy_news and session.carries_on_for is None:
                # News from copies held for it while it waited, or rested.
                self._news_of_copies(session.session_id)
            # Its model answered, or was asked: its conversation went where this start sent it.
            # (Not by its opening being in its transcript, which a run that fails before its
            # first request leaves there too: ``_note_opened``.)
            await self._note_ran_on(session)
        if kind == "usage":
            # Counted whether or not it can be noted among the commission's
            # events (a request with no text in front of it is the first
            # the host sees of a run, so that the commission was opened
            # is noted here as well): a ledger that does not take a note
            # may take what was used a moment later, and what it does
            # not take is owed. Left out when a note fails, the request
            # would be missing from the account, and from what the limit
            # goes by. What the noting failed with is raised as before,
            # once it is counted.
            try:
                if at_work:
                    await self._note_opened(session)
                await self._flush(session)
                await self._ledger.append_event(session.commission_id, str(kind), self._compact(event))
            finally:
                await self._on_usage(session, event)
            return
        if kind == "model_error":
            err_model = str(
                event.get("model")
                or (session.model[1] if session.model is not None and len(session.model) >= 2 else "")
                or "task_agent"
            )
            if event.get("ephemeral"):
                err_call_type = "task_agent_ephemeral"
            elif event.get("summary"):
                err_call_type = "task_agent_compact"
            else:
                err_call_type = "task_agent"
            self._record_token_tracker_error(model=err_model, call_type=err_call_type)
            return
        if kind == "model_fallback":
            try:
                if at_work:
                    await self._note_opened(session)
                await self._flush(session)
                await self._ledger.append_event(session.commission_id, str(kind), self._compact(event))
            finally:
                await self._on_model_fallback(session, event)
            return
        if at_work:
            try:
                await self._note_opened(session)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the end of a run is acted on all the same, see below
                if kind not in ("ended", "error"):
                    raise
                # Like the event itself where it cannot be put on record:
                # an end that is not acted on would leave the senders of
                # what the run took without word, and the session's place
                # held. That the commission was opened is noted later.
                logger.warning("noting that a commission was opened failed; its run's end is acted on all the same", exc_info=True)
        if kind == "thinking":
            delta = str(event.get("delta") or "")
            if event.get("begins") is True:
                # Its runtime begins to think anew (a part of its own, or a request tried again):
                # what it thought before is another thought.
                await self._end_thought(session)
            if not delta:
                return
            if session.text or session.updates:
                await self._flush(session)
            else:
                session.reply_id = None
            if session.thought_seq is None:
                session.thought_seq = await self._journal_row(session, "thinking", {})
                session.thought, session.thought_size = [], 0
            if session.thought_seq is not None and delta:
                from nekopower.host.journal.text import units

                self._journal_delta(
                    session, f"{session.commission_id}:{session.thought_seq}", "thinking", session.thought_size, delta
                )
                session.thought.append(delta)
                session.thought_size += units(delta)
            return
        if kind == "text":
            from nekopower.host.journal.text import units

            delta = str(event.get("delta") or "")
            if session.reply_id is None:
                begun = await self._journal_row(session, "reply_start", {})
                session.reply_id, session.reply_size = (f"{session.commission_id}:{begun}" if begun is not None else ""), 0
            if session.reply_id:
                self._journal_delta(session, session.reply_id, "reply", session.reply_size, delta)
            session.reply_size += units(delta)
            session.text.append(delta)
            session.text_size += len(delta)
            if session.text_size >= TASK_AGENT_EVENT_TEXT_MAX_CHARS:
                await self._flush(session, ending=False)
            return
        if kind == "tool_update":
            call_id = str(event.get("tool_call_id") or "")
            piece = str(event.get("text") or "")
            seq = session.call_seqs.get(call_id)
            if seq is not None and piece:
                from nekopower.host.journal.text import units

                buffered = session.output_pending.get(call_id, 0)
                self._journal_delta(
                    session, f"{session.commission_id}:{seq}", "tool", session.output_sizes.get(call_id, 0) + buffered, piece
                )
                session.output_pending[call_id] = buffered + units(piece)
            session.updates.setdefault(call_id, []).append(piece)
            session.update_names[call_id] = str(event.get("tool_name") or "")
            return
        try:
            await self._flush(session)
            payload = self._compact(event)
            wholes = await self._journal_wholes(session, str(kind), event, payload)
            try:
                written = await self._ledger.append_event(session.commission_id, str(kind), payload)
            except (Exception, asyncio.CancelledError):
                self._forgo_wholes(session, [text for _field, text in wholes])
                raise
            call_id = str(event.get("tool_call_id") or "")
            if kind == "tool_start" and call_id:
                session.call_seqs[call_id] = written
            # The whole, by the row of the call it is of (``nekopower.host.journal.fulltext``).
            of = written if kind == "tool_start" else session.call_seqs.get(call_id)
            for field_name, text in wholes:
                if of is not None:
                    self.journal_texts.put(await self._journal_dir(session), session.commission_id, of, field_name, text)
                else:
                    self._forgo_wholes(session, [text])
            if kind == "tool_end":
                session.output_sizes.pop(call_id, None)
                session.output_pending.pop(call_id, None)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - what the event means is acted on all the same, see below
            if kind not in ("ended", "error"):
                raise
            # That a run or the session ended, or that the session refused
            # what it was sent, is not on record. It is acted on all the
            # same: left at that, what the session was handed would stay on
            # record as on its way with nobody to put it back, and a
            # session that is gone would keep its place.
            logger.warning("putting a runtime event (%s) on record failed; it is acted on all the same", kind, exc_info=True)
        if kind == "report":
            await self._on_report(session, event)
        elif kind in ("tool_start", "tool_end"):
            self._schedule_doing_update(session.commission_id)
        elif kind == "ended":
            # The run is over, and with it the turn of the journal.
            session.turn_id = None
            await self._on_ended(session, event)
        elif kind == "error":
            await self._on_error(session, event, refused)
            if refused_answer is not None:
                envelope = refused_answer[1]
                if envelope is not None and not envelope.retried and not self._closed:
                    envelope.retried = True
                    self._spawn(self._wake_closed_parent(session.commission_id, envelope))
        elif kind == "model_capability":
            await self._on_model_capability(session, event)
        elif kind == "compacted":
            # A summary made in the course of a commission ends the count
            # of failed ones while idle (``_idle_compact_failures``).
            self._idle_compact_failures.pop(session.session_id, None)
            if not event.get("staged"):
                self._last_cache_request_at.pop(session.session_id, None)
                await self._ledger.update_session(session.session_id, compacted_at=self._ledger._clock())

    def _clear_doing_state(self, commission_id: str) -> None:
        """Drop throttled HUD ``doing`` state and cancel any trailing timer for ``commission_id``."""
        timers = getattr(self, "_doing_pending_timers", None)
        if isinstance(timers, dict):
            handle = timers.pop(commission_id, None)
            if handle is not None:
                handle.cancel()
        last_sent = getattr(self, "_doing_last_sent_at", None)
        if isinstance(last_sent, dict):
            last_sent.pop(commission_id, None)
        last_text = getattr(self, "_doing_last_text", None)
        if isinstance(last_text, dict):
            last_text.pop(commission_id, None)

    def _doing_now(self) -> float:
        """Return monotonic event-loop seconds for HUD ``doing`` throttling."""
        return asyncio.get_running_loop().time()

    def _schedule_doing_timer(self, delay: float, callback: Callable[[], None]) -> Any:
        """Schedule a trailing HUD ``doing`` callback on the running event loop."""
        return asyncio.get_running_loop().call_later(delay, callback)

    def _schedule_doing_update(self, commission_id: str) -> None:
        """Schedule a throttled (<= 1 Hz) event-driven HUD ``doing`` refresh for ``commission_id``."""
        if getattr(self, "_on_doing", None) is None or getattr(self, "_closed", False):
            return
        from config.nekopower_settings import TASK_AGENT_HUD_DOING_THROTTLE_SECONDS

        try:
            now = self._doing_now()
        except RuntimeError:
            return
        throttle = max(0.0, float(TASK_AGENT_HUD_DOING_THROTTLE_SECONDS))
        last_sent = self._doing_last_sent_at.get(commission_id)
        if last_sent is None or (now - last_sent) >= throttle:
            pending = self._doing_pending_timers.pop(commission_id, None)
            if pending is not None:
                pending.cancel()
            self._doing_last_sent_at[commission_id] = now
            self._spawn(self._push_doing(commission_id))
            return
        if commission_id not in self._doing_pending_timers:
            delay = max(0.01, throttle - (now - last_sent))

            def _fire(cid: str = commission_id) -> None:
                self._doing_pending_timers.pop(cid, None)
                if self._closed or self._on_doing is None:
                    return
                try:
                    self._doing_last_sent_at[cid] = self._doing_now()
                except RuntimeError:
                    return
                self._spawn(self._push_doing(cid))

            try:
                self._doing_pending_timers[commission_id] = self._schedule_doing_timer(delay, _fire)
            except RuntimeError:
                return

    async def _push_doing(self, commission_id: str) -> None:
        """Read recent tool calls and emit the deduplicated HUD ``doing`` line."""
        callback = self._on_doing
        if callback is None or self._closed:
            return
        from nekopower.host.commission_archive import extract_doing_step

        try:
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.status != "working" or commission.parent_id is not None:
                self._clear_doing_state(commission_id)
                return
            calls = await self._ledger.latest_tool_calls(commission_id)
            doing = extract_doing_step(commission, calls)
            if doing == self._doing_last_text.get(commission_id):
                return
            self._doing_last_text[commission_id] = doing
            callback(commission_id, doing)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - best-effort HUD hint never breaks runtime event pump
            logger.debug("pushing HUD doing update for commission %s failed", commission_id, exc_info=True)

    async def _record_space_read(self, candidate_path: str, commission_id: str, expected_token: Any) -> None:
        """Record best-effort space entry read telemetry off the event pump with a strict timeout."""
        if self._space is None:
            return
        try:
            if await asyncio.wait_for(self._space.contains(candidate_path), timeout=5.0):
                await asyncio.wait_for(
                    self._space.record_read(candidate_path, commission_id, expected_token=expected_token),
                    timeout=5.0,
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - best-effort telemetry never breaks event handling
            logger.debug("recording space read telemetry for %s failed", candidate_path, exc_info=True)

    def _withdraw_pending_space(self, commission_id: str, refused_num: int) -> None:
        """Drop or shift staged space marks/prefetches/taint when a sent message is refused."""
        staged_fp = self._pending_space_fp.get(commission_id)
        if staged_fp is not None:
            num, fp = staged_fp
            if num == refused_num:
                self._pending_space_fp.pop(commission_id, None)
            elif num > refused_num:
                self._pending_space_fp[commission_id] = (num - 1, fp)
        staged_pre = self._pending_prefetched.get(commission_id)
        if staged_pre is not None:
            num, keys = staged_pre
            if num == refused_num:
                self._pending_prefetched.pop(commission_id, None)
            elif num > refused_num:
                self._pending_prefetched[commission_id] = (num - 1, keys)
        staged_taint = self._pending_input_taint.get(commission_id)
        if staged_taint:
            shifted: dict[int, str] = {}
            for num, sid in staged_taint.items():
                if num == refused_num:
                    continue
                shifted[num - 1 if num > refused_num else num] = sid
            if shifted:
                self._pending_input_taint[commission_id] = shifted
            else:
                self._pending_input_taint.pop(commission_id, None)

    def _commit_pending_input_taint(self, commission_id: str, number: int | None) -> None:
        """Synchronously promote staged input taint up to ``number`` onto the commission and session."""
        staged_taint = self._pending_input_taint.get(commission_id)
        if not staged_taint:
            return
        delivered_nums = [num for num in staged_taint if number is None or num <= number]
        for num in delivered_nums:
            sid = staged_taint.pop(num)
            self._mark_tainted(commission_id, sid)
        if not staged_taint:
            self._pending_input_taint.pop(commission_id, None)

    async def _note_space_delivered(self, session: _Session, *, number: int | None = None) -> None:
        """Commit staged space marks, prefetched keys, and answer taint once the runtime accepts their message."""
        staged_fp = self._pending_space_fp.get(session.commission_id)
        if staged_fp is not None and (number is None or number >= staged_fp[0]):
            self._pending_space_fp.pop(session.commission_id, None)
            await self._record_space_marks(session.session_id, staged_fp[1])
        staged_pre = self._pending_prefetched.get(session.commission_id)
        if staged_pre is not None and (number is None or number >= staged_pre[0]):
            self._pending_prefetched.pop(session.commission_id, None)
            if staged_pre[1]:
                self._prefetched_by_session.setdefault(session.session_id, set()).update(staged_pre[1])
        self._commit_pending_input_taint(session.commission_id, number)

    async def _note_opened(self, session: _Session) -> None:
        """Put on record that a commission's opening message is in its session.

        Written once the session is seen to have taken it. A commission
        that is taken up again is then not told a second time what it is;
        one whose start failed before that is.
        """
        await self._note_started_as(session)
        if not session.opening_sent:
            return
        session.opening_sent = False
        try:
            await self._ledger.append_event(session.commission_id, "opened", {
                "session_id": session.session_id,
                **({"partners": list(session.partners_told)} if session.partners_told else {}),
            })
        except asyncio.CancelledError:
            raise
        except Exception:
            # Not on record: noted with the next event of the session.
            session.opening_sent = True
            raise
        # What copies of the session finished, said with that message: left
        # among what an opening tells until it is on record as told, so that
        # it is not steered in meanwhile (``_tell_of_copies``).
        for told in list(self._forks_said.get(session.commission_id, ())):
            try:
                await self._ledger.append_event(told, "told_to_session", {"commission_id": session.commission_id})
            except Exception:  # noqa: BLE001 - told again with the next commission, which does little harm
                logger.warning("noting that a session was told of what a copy of it did failed", exc_info=True)
        self._forks_said.pop(session.commission_id, None)
        # And what its leader handed over, said with the same message.
        for told, ending in list(self._handed_said.get(session.commission_id, ())):
            try:
                # With the ending it was told of: one that ended anew since is told once more.
                await self._ledger.append_event(
                    told, "told_to_leader", {"commission_id": session.commission_id, "ending": ending}
                )
            except Exception:  # noqa: BLE001 - told again with the next commission, which does little harm
                logger.warning("noting that a leader was told what came of a commission it handed over failed", exc_info=True)
        self._handed_said.pop(session.commission_id, None)
        # And whom its task agent took over, said with the same message.
        merged = self._merged_said.pop(session.commission_id, None)
        if merged:
            try:
                await self._ledger.merged_told(merged)
            except Exception:  # noqa: BLE001 - told again with the next commission, which does little harm
                logger.warning("noting that a task agent was told whom it took over failed", exc_info=True)

    async def _note_started_as(self, session: _Session) -> None:
        """Put on record which preset a session's task agent was started under, where a start has that to say.

        The preset the start opened it as (``Session.preset_told``):
        what the next start tells a change by. Where the first message
        of the start tells the task agent of a change, this is called
        once the session is seen to have taken that message
        (``_note_opened``), so that a message that never reached it is
        said again. Not written, it is noted with the next event of the
        session; never, the task agent is told of the change once more.
        """
        preset = session.started_as
        if preset is None:
            return
        session.started_as = None
        try:
            await self._ledger.preset_was_told(session.session_id, preset)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - noted with the next event, or told once more with the next start
            session.started_as = preset
            logger.warning("noting the preset a session was started under failed", exc_info=True)

    async def _note_ran_on(self, session: _Session) -> None:
        """Put on record that a session's task agent ran on the model this start sent it to, where a start has that to say.

        Called once an event shows a run of the start at work
        (``_Session.started_on``, ``_shows_run_at_work``): its model
        was asked, so its conversation went there. Not written, it is noted with the next such
        event; never, the session is not summed up while idle until a
        start says so (``_idle_model``).
        """
        ident = session.started_on
        if ident is None:
            return
        session.started_on = None
        try:
            await self._ledger.model_ran(session.session_id, ident)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - noted with the next event; until then it is not summed up while idle
            session.started_on = ident
            logger.warning("noting the model a session was started on failed", exc_info=True)

    def _summary(self, text: str) -> str:
        from config.nekopower_settings import TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        return truncate_to_tokens(text, TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS)

    def _push_milestone(self, session: _Session, summary: str) -> None:
        """Tell the HUD the milestone a task agent reported while it goes on working.

        It is on record already, as the report it is, under the commission
        its session works on (``Ledger.latest_milestone`` reads it back for a
        query, and for a card made anew). So the card is told whatever session
        reported it, a copy too: a copy works on a commission of its own,
        queued behind the session it was made of, and that commission's card
        and a query are to say the same of it.
        """
        callback = getattr(self, "_on_milestone", None)
        if callback is None or self._closed:
            return
        from config.nekopower_settings import MILESTONE_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        text = truncate_to_tokens(" ".join(summary.split()), MILESTONE_MAX_TOKENS)
        if not text:
            return
        try:
            callback(session.commission_id, text)
        except Exception:  # noqa: BLE001 - showing it must not disturb the work
            logger.debug("a milestone listener failed", exc_info=True)

    async def _on_report(self, session: _Session, event: dict[str, Any]) -> None:
        status = str(event.get("status") or "")
        summary = str(event.get("summary") or "")
        details = str(event.get("details") or "")
        if status == "progress":
            self._push_milestone(session, summary)
            if event.get("done_so_far") is True and session.handing_over is None:
                # As where it reports its commission over, which it does without a report from here on, maybe.
                await self._takes_its_question_back(session, "ready")
            return
        if session.handing_over is not None:
            # Handed over already: whoever has it now reports on it.
            return
        commission_id = session.commission_id
        if status == "waiting":
            if session.carries_on_for is not None and session.handing_back is not None:
                # Handed back already: the session itself goes on with it,
                # and asks what it needs to there.
                return
            question = {"kind": "report", "question": summary, "details": details, "id": uuid.uuid4().hex}
            moved = await self._ledger.transition(
                commission_id,
                "waiting_user",
                reason="the task agent needs an answer",
                # (A report of a run on its way out, whose commission was queued again meanwhile, is
                # refused, as it was before a queued commission could wait for the user at all.)
                only_from=("working",),
                pending_question=json.dumps(question, ensure_ascii=False),
            )
            if moved.applied and moved.commission is not None:
                session.awaiting_prompt = True
                session.question_id = question["id"]
                session.run_ended = False
                session.held_answer = None
                if session.carries_on_for is not None and session.handing_back is None:
                    # A copy that was to hand its commission back asked the
                    # user instead: what it is to do next is the answer's to
                    # say. A call that changes something after it hands the
                    # commission back anew.
                    session.hand_back, session.hand_back_left, session.findings = None, None, []
                await self._reporter.question(moved.commission, question)
            return
        target = _REPORT_TO_STATUS.get(status)
        if target is None:
            return
        text = f"{summary}\n{details}" if details else summary
        if session.carries_on_for is not None and (session.hand_back is not None or session.handing_back is not None):
            # A copy that called a tool which changes something, and reports
            # (done, stuck) all the same: the change was not made, so the
            # commission is not over. What it reports is what it found, and
            # it goes back to the session itself as any copy that called
            # such a tool does.
            if session.handing_back is None:
                # What it wrote since it was told to write down what it found
                # came in pieces as it was streamed: joined as it came.
                found = "".join(session.findings).strip()
                await self._hand_back_or_later(session, said=f"{found}\n{text}".strip() if found else text)
            return
        raw_artifacts = event.get("artifacts")
        report_artifacts = (
            [str(item).strip() for item in raw_artifacts if isinstance(item, str) and item.strip()]
            if isinstance(raw_artifacts, list)
            else []
        )
        sent_before = session.sent
        pr_permit = session.pr_permit if event.get("create_pr") is True else None
        session.pr_permit = None
        await self._takes_its_question_back(session, status)
        if target == "done" and await self._lands_first(
            session,
            text=text,
            reason=f"the task agent reported {status}",
            delivery=event.get("delivery"),
            artifacts=report_artifacts,
            pr_repository=session.pr_repository if event.get("create_pr") is True else "",
            pr_permit=pr_permit,
        ):
            # Worked on in a git worktree: what it changed is landed in its
            # project's directory first, and the commission is done then.
            return
        await self._end(
            commission_id,
            target,
            reason=f"the task agent reported {status}",
            text=text,
            suggested_delivery=event.get("delivery"),
            result_summary=self._summary(text),
            report_artifacts=report_artifacts,
            unless=(lambda: session.sent != sent_before) if target == "done" else None,
        )

    async def _takes_its_question_back(self, session: _Session, status: str) -> None:
        """A session that stands at a question it put to the user reports its commission over: the question is taken back.

        One that waits for an answer is given a turn by what a task
        agent it started hands back (``_tell_parent``), and may find in
        that turn that it needs no answer any more: the work is done, or
        it cannot be. So may one that said it waits when it only waited
        for its task agents. A commission that waits for the user is not
        ended by a report as it stands (the ledger refuses it), and
        would stay at a question nobody needs answered. It is set back
        to work first, by which the question is gone from its card, and
        the report is then acted on as any.

        Not where the user answered meanwhile and the answer is kept for
        the end of this run (``held_answer``) or on its way
        (``untaken_answer``): what the user said is not passed over. The
        report is refused as before, and the answer is the session's
        next work.
        """
        if not session.awaiting_prompt or session.held_answer is not None or session.untaken_answer is not None:
            return
        commission_id = session.commission_id
        # Before anything is awaited: an answer that comes in while the ledger is written is
        # not taken for a question that is being taken back (``answer`` turns it away, and what
        # the user said in chat is said to the commission as anything else is). Taken, it
        # would be kept for the end of a run whose commission is over by then, and reach nobody.
        asked, session.question_id = session.question_id, ""
        session.awaiting_prompt = False
        try:
            moved = await self._ledger.transition(
                commission_id, "working", reason="the task agent went on without the answer", only_from=("waiting_user",)
            )
        except BaseException:
            session.awaiting_prompt, session.question_id = True, asked
            raise
        if not moved.applied:
            # Not at a question by the ledger: nothing to take back, and the report is acted on as it would be.
            return
        try:
            await self._ledger.append_event(commission_id, "question_withdrawn", {"question": asked, "report": status})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - for the record; the report is acted on all the same
            logger.warning("noting that commission %s took its question back failed", commission_id, exc_info=True)

    async def _run_over(self, commission_id: str) -> None:
        """A commission's run is over: what lasted for the run ends with it.

        That is the desktop and the browser it occupied (another commission
        may have them now), and what the user allowed "once" for the
        keyboard and mouse and for the browser.
        """
        self._cancel_control_calls(commission_id)
        self._permissions.end_run(commission_id)
        if self._leases is not None:
            self._leases.release(commission_id)
        session = self._sessions.get(commission_id)

        def discard_source(receipt):
            if session is not None:
                session.job_sources.pop(receipt, None)

        await self._execution_audit.end_run(commission_id, discard_source)

    async def _remind_of_window(self, session: _Session, base_url: Any, model: Any, was: int) -> None:
        """Have the user told, once for each model, that its window is smaller than was assumed.

        The sessions of the model are managed for the smaller window from
        now on without anyone doing anything; the user is told so that
        they set the model's context length themselves. Said to her, with
        her next turn (``Reporter.note``): no model is called for it.
        """
        from config.prompts.prompts_nekopower_brain import MODEL_WINDOW_REMINDER_FALLBACK_EN

        window = await self._model_capabilities.claim_window_reminder(base_url, model)
        if window is None:
            return
        try:
            commission = await self._ledger.get(session.commission_id)
            if commission is None:
                raise LookupError("the commission that learned it is gone")
            model_name = str(model or "")
            text = MODEL_WINDOW_REMINDER_FALLBACK_EN.format(
                model=model_name, was=was, window=window
            )
            ui_notice = {
                "parts": [
                    {
                        "key": "agent.hudNotice.modelWindowReminder",
                        "params": {"model": model_name, "was": was, "window": window},
                        "fallback": text,
                    }
                ]
            }
            await self._reporter.note(
                commission.lanlan_name,
                about="context_window",
                text=text,
                ui_notice=ui_notice,
                commission=commission,
            )
        except asyncio.CancelledError:
            # Shutting down: not told, so not on record as told.
            self._model_capabilities.unclaim_window_reminder(base_url, model)
            raise
        except Exception:  # noqa: BLE001 - not told this time: told with the next refusal
            logger.warning("telling the user of the window of the task agent model failed", exc_info=True)
            self._model_capabilities.unclaim_window_reminder(base_url, model)
            return
        # Written down once it is written out. Stopped in between, the user
        # is told a second time rather than never.
        await self._model_capabilities.confirm_window_reminder(base_url, model, window)

    async def _on_model_capability(self, session: _Session, event: dict[str, Any]) -> None:
        """Remember what a session learned about its model: that it takes no pictures, or how small its window is."""
        window = event.get("context_window")
        if window is not None and self._model_capabilities is not None and session.model is not None:
            # The session manages its conversation for that window already;
            # sessions started for this model later are given it from the start.
            base_url, model = session.model
            try:
                # What its sessions are managed for when nothing was learned:
                # what the user set, else the preset.
                described = await self._model_capabilities.describe_window(base_url, model)
                was = int(described.get("set") or described["default"])
                if await self._model_capabilities.note_context_window(base_url, model, window):
                    logger.info("task agent model %s states a window of %s tokens; used from now on", model, window)
                await self._remind_of_window(session, base_url, model, was)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - learned again from the next refusal
                logger.warning("remembering the window of the task agent model failed", exc_info=True)
        if event.get("supports_images") is not False:
            return
        if self._gateway is not None:
            # For this session at once: its screenshots no longer reach the
            # model, so the tools that work from them are of no use to it.
            self._gateway.images_refused(session.commission_id)
        if event.get("lasting") is False or self._model_capabilities is None or session.model is None:
            # Said of this session's pictures only: nothing about the model.
            return
        base_url, model = session.model
        try:
            if await self._model_capabilities.note_images_refused(base_url, model, event.get("reason")):
                logger.info("task agent model %s takes no pictures; tools that need them are left out from now on", model)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - learned again from the next refusal
            logger.warning("remembering that the task agent model takes no pictures failed", exc_info=True)

    async def _on_model_fallback(self, session: _Session, event: dict[str, Any]) -> None:
        """Log a runtime single-hop availability fallback without exposing credentials."""
        fallback_from = str(
            event.get("from_model")
            or (session.model[1] if session.model is not None and len(session.model) >= 2 else "")
            or "task_agent"
        )
        if event.get("ephemeral"):
            fb_call_type = "task_agent_ephemeral"
        elif event.get("summary"):
            fb_call_type = "task_agent_compact"
        else:
            fb_call_type = "task_agent"
        self._record_token_tracker_error(model=fallback_from, call_type=fb_call_type)
        logger.warning(
            "task agent %s fell back from %s to %s (reason=%s, status=%s, window_shrunk=%s, compacted=%s)",
            session.session_id,
            event.get("from_model"),
            event.get("to_model"),
            event.get("reason") or "unknown",
            event.get("status_code"),
            bool(event.get("window_shrunk")),
            bool(event.get("compacted")),
        )

    async def _on_ended(self, session: _Session, event: dict[str, Any]) -> None:
        """Act on the end of a run, or of the session; nothing is handed to the session while this looks.

        What a run's end means takes a few looks at the ledger to tell
        (is the commission done, does it rest, does it wait for task
        agents). Something steered into the session in between would
        start a run that this then closes, and be lost with it. Whether
        the session took more than the run that ended (``inputs`` against
        ``sent``) is read first thing, before anything is awaited, and
        from then until this returns ``_hand_to`` keeps back what waits.
        """
        session.settling += 1
        try:
            # Whoever wrote to the session and asked to hear back is told
            # that the turn is over, and what came of it: once, by the host,
            # with no model asked. Of the notes this run took, which the
            # event bounds (the texts the session had taken when the run
            # ended): where something said meanwhile has begun another run,
            # that one tells of its own notes with its own words, and not
            # of these. (An end that names no number is the session's: of
            # all it took.)
            upto = _number(event.get("inputs"))
            said = str(event.get("text") or "")
            if upto is not None:
                # What the run took is not refused any more.
                _not_refused(session, upto)
                if event.get("reason") == "completed":
                    await self._note_space_delivered(session, number=upto)

            waited = self._waited_behind(session, event)

            async def told() -> None:
                self._end_kept(session, event)
                # Not in hand any more from here on, for shutting down to
                # keep a second time: what is told next is kept where it
                # is cut off (``_turn_over``).
                session.ending = None
                await self._turn_over(session, said, upto)

            try:
                await self._act_on_end(session, event)
            except asyncio.CancelledError:
                if self._closed:
                    # Cut off as the host shuts down (whoever handles the
                    # events was stopped while the ledger was asked). The
                    # run is over and took what it took: kept, with its
                    # words, where shutting down writes it before the
                    # ledger is closed.
                    self._owe_turn(session, said, upto)
                raise
            except Exception:
                # What the end means could not be made out (the ledger was
                # not to be read, asked again as it was). The run is over
                # all the same, and took the notes it took: their senders
                # are told of it, with these words, now or once the ledger
                # can be written. Left to a later run, they would be told
                # with that run's words, or of nothing.
                await told()
                await self._go_on_with(session, *waited)
                raise
            await told()
        finally:
            session.settling -= 1

    @staticmethod
    def _waited_behind(session: _Session, event: dict[str, Any]) -> tuple[list[tuple[int, str]], list[int]]:
        """Return what waited in a session behind a turn that failed: the texts (``_Session.to_tell``), and the wake requests others brought.

        None where that turn was handed nothing (the runtime could not
        ask whether it may go on, say): the next would come to the same.
        """
        upto = _number(event.get("inputs"))
        if event.get("reason") != "error" or upto is None or not _numbers(event, "open_inputs"):
            return [], []
        said = [session.to_tell[number] for number in sorted(session.to_tell) if number > upto]
        return said, [wake for number, wakes in session.handed.items() if number > upto for wake in wakes]

    async def _go_on_with(self, session: _Session, waited: list[tuple[int, str]], wakes: list[int]) -> None:
        """Send on what waited behind a turn that failed, where what its end means could not be acted on.

        The runtime leaves that to the host, which closes the session and
        tells it with the next start. Here it did neither: the commission is
        at work on record, in a session with nothing under way. What the
        failed turn was handed is not sent again: refused once, it would be
        again, and each time what follows is fewer.
        """
        commission_id = session.commission_id
        runtime = self._runtime_of(session)
        if (
            self._closed or runtime is None or session.closing or self._sessions.get(commission_id) is not session
            or session.handing_back is not None or session.handing_over is not None
            or (session.stands is not None and session.stands.status in ENDED_STATUSES)
        ):
            return
        if wakes:
            session.handed = {
                number: left for number, brought in session.handed.items()
                if (left := [wake for wake in brought if wake not in wakes])
            }
            await self._put_back(wakes)
        session.to_tell = {number: said for number, said in session.to_tell.items() if said not in waited}
        for _serial, text in waited:
            # (Kept for the next start by now, where the failure could not be written.)
            kept = self._carried.get(commission_id, [])
            at = next((index for index, said in enumerate(kept) if said is text), None)
            if at is not None:
                self._carried[commission_id] = [*kept[:at], *kept[at + 1:]]
        for index, (_serial, text) in enumerate(waited):
            human = not isinstance(text, (_Unsaid, _Found, _NonHumanNote))
            try:
                sent = await self._send_text(runtime, session, "steer", text, human=human, keep=True)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - what the end could not be acted on for is what is raised
                logger.warning("sending on what waited in session %s failed", session.session_id, exc_info=True)
                sent = False
            if not sent:
                session.refused_to_tell.extend(waited[index:])
                return

    def _end_kept(self, session: _Session, event: dict[str, Any]) -> None:
        """Keep what the senders of a run's notes are told of it, for a text that is said to be taken after it.

        With how the commission stands as the run is over, and not as a
        later run leaves it. Of a run that names texts it leaves open
        (``open_inputs``): only of those can it be said later that the
        run took them. Kept for as long as one of them is still open
        here, however many runs come and go before it is heard of
        (``_ends_kept``); a run that names none keeps nothing.
        """
        named = event.get("open_inputs")
        left = frozenset(number for number in (named if isinstance(named, list) else ()) if _number(number) is not None)
        said = str(event.get("text") or "")
        session.ends.append((_number(event.get("run")), left, *self._told(said, session.stands)))
        _ends_kept(session)

    async def _act_on_end(self, session: _Session, event: dict[str, Any]) -> None:
        from nekopower.runtime.protocol import PROCESS_EXITED_ERROR

        commission_id = session.commission_id
        reason = event.get("reason")
        if "waking_jobs" in event and isinstance(event.get("waking_jobs"), int):
            session.waking_jobs = max(0, int(event["waking_jobs"]))
        if reason != "closed" and event.get("redirected") is True:
            # Soft redirect (LOOP-16): the runtime ended the previous turn to
            # launch the redirected turn inside this exact hot session; keep
            # the commission working and do not close the session.
            return
        if reason == "aborted" and session.unloaded_for_wait:
            # Idle waiting_user runtime unload (MULTI-09): wait for the
            # matching ``closed`` event to release the slot while keeping
            # the commission in ``waiting_user`` on the ledger.
            return
        if session.wind_up_left is not None:
            # A run of one that was told to hand over what it has is over.
            # Given more of the same round (it asked the user something,
            # and is answered), it is told again: see ``_wind_up_step``.
            session.wind_up_told_again = False
        if session.closing and reason == "error" and event.get("error") == PROCESS_EXITED_ERROR:
            # A close was asked for, and the runtime process went away
            # before answering it: the close will not come back. It ends
            # as that close would have, an answer it held included; the
            # commission's status is the close's business, not an error's.
            # Any other error while closing is followed by the close's own end.
            reason = "closed"
        inputs = event.get("inputs")
        # The end of a run that took fewer texts than were sent is followed
        # by another run, which may be under way already and using what this
        # one would let go of. Only an end that leaves the session idle, or
        # gone, ends what lasted for the run.
        if not (reason == "completed" and isinstance(inputs, int) and inputs < session.sent):
            self._graceful_wind_up.pop(commission_id, None)
            await self._run_over(commission_id)
        if session.handing_back is not None:
            # A copy that handed its commission back (``_hand_back``): what
            # its run says as it stops decides nothing, and once it is
            # closed the commission goes on in the session itself.
            if reason == "closed":
                await self._handed_back(session)
            return
        if session.handing_over is not None:
            # A leader that handed its commission over (``_cb_hand_over``):
            # what its run says as it stops decides nothing. The session is
            # closed, and once it is the commission goes on in the task
            # agent it was handed to.
            if reason == "closed":
                await self._handed_over(session)
            elif not session.closing:
                try:
                    await self._close_session(session)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - asked again by a task of its own
                    logger.warning(
                        "closing a leader's session to hand its commission over failed; asked again", exc_info=True
                    )
                    self._spawn(self._close_leader_later(session))
            return
        if reason == "closed":
            # Put back unsent wake requests before claiming kept/unloaded
            # answers so any answer arriving during `_put_back` is captured
            # and handed to cold resume rather than dropped when the slot releases.
            handed = [wake for wakes in session.handed.values() for wake in wakes]
            session.handed = {}
            if handed and not self._closed:
                # (Shutting down, they stay as they are: on record as on
                # their way, which the next process puts right.)
                await self._put_back(handed)
            # An answer kept for a run that never came is not lost with the
            # session: it takes the commission up again from its transcript.
            kept, session.held_answer = session.held_answer, None
            # An answer submitted during idle waiting_user unload handoff is
            # forwarded directly to cold resume once the slot is released.
            unloaded, session.unloaded_answer = session.unloaded_answer, None
            # An answer already sent but not taken: the refusal that would
            # fail the commission now finds no session and is ignored, so
            # without this it would stay working for nobody.
            untaken, session.untaken_answer = session.untaken_answer, None
            if not await self._release_and_handoff_closed_answer(
                commission_id, kept=kept, unloaded=unloaded, untaken=untaken
            ):
                if (
                    not self._closed
                    and session.keep_notes
                    and not session.unloaded_for_wait
                    and self._notes.get(commission_id)
                ):
                    self._spawn(self._handoff_preserved_notes(commission_id))
            return
        commission = await self._looked(lambda: self._ledger.get(commission_id))
        if commission is None:
            return
        if reason == "completed":
            if isinstance(inputs, int) and inputs < session.sent:
                # Text sent after this run had finished (a result from a
                # task agent it started, or something the user said) started
                # another run. That run's end decides; this one's is kept in
                # case the text is refused and no such run comes.
                session.held_end = event
                return
            session.held_end = None
            if (
                commission.status == "working"
                and session.keep_notes
                and self._notes.get(commission_id)
                and not session.closing
                and self._runtime_of(session) is not None
            ):
                # Pending post-answer notes are awaiting retry: drain them onto the
                # live session before letting this run complete or close the session.
                before_sent = session.sent
                await self._drain_steered_notes(commission_id, session)
                if session.sent > before_sent:
                    session.held_end = event
                    return
                if self._notes.get(commission_id):
                    try:
                        await self._close_session(session)
                    except Exception:  # noqa: BLE001 - retry task remains responsible for handoff
                        logger.warning(
                            "closing session %s with undelivered post-answer notes failed",
                            commission_id,
                            exc_info=True,
                        )
                    return
            if session.hand_back is not None and await self._hand_back_or_later(session, said=str(event.get("text") or "")):
                # A copy that was told to write down what it found for the
                # session itself did, and ended its run: handed back. So is
                # one whose run ended right after the call that changes
                # something (it made as many requests as it may), before
                # it was told: what it said last is what it found.
                return
            if commission.status == "waiting_user" and session.awaiting_prompt:
                # It asked for an answer and stopped; the session stays for the answer.
                session.run_ended = True
                if session.held_answer is not None:
                    await self._deliver_answer(session, session.held_answer)
                return
            if commission.status == "working" and session.wind_up_left is not None:
                # It was told to hand over what it has, the user having
                # allowed no more to be used, and ended its run without a
                # closing report: its last words are what it handed over,
                # and the commission is stuck, not done. Whatever task
                # agents it started are not waited for.
                event_text = str(event.get("text") or "")
                artifacts = event.get("artifacts") or ()
                if event_text:
                    text, shown, ui_notice = event_text, None, None
                else:
                    text, shown, ui_notice = await self._usage_stopped_notice(commission)
                # As the notice is told: a runtime that counts no tokens is limited by time and messages.
                counts_tokens = self._runtimes.capabilities(commission.runtime).usage == "full"
                await self._end(
                    commission_id,
                    "blocked",
                    reason=_USAGE_REASON if counts_tokens else _WORK_REASON,
                    text=text,
                    shown=shown,
                    ui_notice=ui_notice,
                    result_summary=self._summary(text),
                    report_artifacts=artifacts,
                )
            elif commission.status == "working":
                if self._run_over_in_tree(session, event):
                    # It said it is done, in a git worktree, and what it
                    # changed is being landed: that decides, and its session
                    # stays for what a clash may send it back to.
                    return
                # A blocked child has reported already and its session is
                # gone; it produces nothing more to wait for.
                if await self._looked(lambda: self._ledger.select(parent_id=commission_id, statuses=_STILL_WORKING)):
                    # Task agents it started are still at work. Their results
                    # arrive as messages and start its next run; it is not done.
                    session.idle = not (isinstance(inputs, int) and inputs < session.sent)
                    if not session.idle:
                        # Something was sent while the ledger was asked: a
                        # run is on its way. This end is kept for where that
                        # text is refused, and the session idle after all.
                        session.held_end = event
                    return
                if await self._rests(session, commission, event):
                    # It asked to be woken (a time it set, word of a note it
                    # sent) and that is still to come: it is not done either.
                    return
                if isinstance(inputs, int) and inputs < session.sent:
                    # Something was said to the session while the ledger was
                    # asked (it may have been asked more than once): a run
                    # is under way again, and ended here it would be closed
                    # under that run. Its end decides, as where this was
                    # seen at the outset.
                    session.held_end = event
                    return
                # The run ended without a closing report: its last words are the result.
                text = str(event.get("text") or "")
                artifacts = event.get("artifacts") or ()

                def went_on() -> bool:
                    return isinstance(inputs, int) and inputs < session.sent

                if not went_on() and await self._lands_first(
                    session, text=text, reason="the run completed", run_over=True, artifacts=artifacts,
                    delivery=event.get("delivery"),
                ):
                    # Worked on in a git worktree: done once what it changed is landed.
                    session.idle = True
                    return
                # (Writing it asks the ledger once more, and again where
                # that fails: looked at there too, for what is said to the
                # session in that while. What is said after that look waits
                # until it is written: ``hold``.)
                ended = await self._end(
                    commission_id,
                    "done",
                    reason="the run completed",
                    text=text,
                    result_summary=self._summary(text),
                    report_artifacts=artifacts,
                    suggested_delivery=event.get("delivery"),
                    unless=went_on,
                    hold=True,
                )
                if not ended and went_on():
                    session.held_end = event
                    return
        elif reason == "aborted":
            if not session.wound_up:
                # (One the host ended itself, for what it used, was put
                # down as stuck before its run was stopped: it stays so.)
                await self._end(commission_id, "cancelled", reason="the run was stopped", text="")
        elif reason == "error":
            if event.get("error") != PROCESS_EXITED_ERROR and (
                event.get("model_error") is True or event.get("stop_reason") == "error"
            ):
                err_model = str(event.get("error_model") or "")
                if not err_model and session.model is not None and len(session.model) >= 2:
                    err_model = str(session.model[1] or "")
                self._record_token_tracker_error(
                    model=err_model or "task_agent",
                    call_type="task_agent",
                )
            error_kind = event.get("error_kind")
            if isinstance(error_kind, str) and error_kind:
                try:
                    await self._ledger.append_event(
                        commission_id,
                        "error_classified",
                        {"error_kind": error_kind, "error": str(event.get("error") or "")[:300]},
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - classification note is diagnostic only
                    logger.debug("noting classified error failed", exc_info=True)
            # A start's texts are numbered from 1, its first work (its opening, where it has
            # one) first: a run that says it took none of them (it ended before it was sent
            # anything: the host could not say it may be worked on, say) took nothing this start sent.
            inputs = event.get("inputs")
            # What it had begun to act on reached it, though no ``taken`` says so: said again, it might be done twice.
            worked_on = _numbers(event, "worked_on")
            for number in worked_on:
                session.to_tell.pop(number, None)
            if session.sent == 0 or (isinstance(inputs, int) and inputs == 0):
                # Ended before its prompt was sent (the runtime process
                # went away meanwhile), or before it was taken: what it was
                # to send is kept, and again once the failure is written,
                # for what came meanwhile.
                self._keep_unsent(session)
                error = str(event.get("error") or "")
                # Nothing of it was taken: it did not start, rather than stop. (Not so of a
                # commission opened by an earlier start, which this one only went on with.)
                said = "start" if session.sent == 0 or session.opening_sent else "run"
                await self._fail(
                    commission_id, error or "the run failed", said=said, detail=error, free=session.free,
                    stuck_on=self._stuck_on_account(session, event),
                )
                self._keep_unsent(session)
            else:
                # A run takes its prompt into the session's transcript before
                # its first model request, and the next start goes on from
                # that transcript: what was kept is there, and is not sent
                # again; nor is what the commission is, if this run took that.
                # (``inputs`` counts what the run was given. An agent may refuse
                # what it is given, and act on none of it: then it is told again.
                # A runtime that says nothing of what it was given is taken to
                # have it.)
                exited = event.get("error") == PROCESS_EXITED_ERROR
                has_it = session.taken > 0 or bool(worked_on) or not (isinstance(inputs, int) or exited)
                if has_it:
                    session.carried = []
                self._keep_untold(session)
                if has_it and not exited:
                    try:
                        await self._note_opened(session)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - the run failed all the same, see below
                        # What the run failed with is what is written and
                        # acted on: the commission fails and its session is
                        # let go. That it was opened is noted with a later
                        # event, as where any event fails to note it.
                        logger.warning("noting that a commission was opened failed; its run failed all the same", exc_info=True)
                # (Said by the host for a runtime process that went away:
                # nothing tells how far that got with what it was sent. What
                # the commission is, is then said again when it is taken up;
                # twice in the transcript does less harm than not at all.)
                error = str(event.get("error") or "")
                await self._fail(
                    commission_id, error or "the run failed", said="run", detail=error, free=session.free,
                    stuck_on=self._stuck_on_account(session, event), at_work=True,
                )
        await self._end_what_it_started(commission_id)
        if reason == "error":
            # What was said to it while its end was written and acted on.
            self._keep_untold(session)
        await self._close_session(session)

    def _keep_untold(self, session: _Session) -> None:
        """``_keep_unsent`` for a session that was at work: where something said to it did not get through, or waits yet."""
        if session.carried or session.to_tell or session.refused_to_tell or self._notes.get(session.commission_id):
            self._keep_unsent(session)

    @staticmethod
    def _stuck_on_account(session: _Session, event: dict[str, Any]) -> RuntimeUnavailable | None:
        """Return what a run that went wrong is stuck on where that is the account it works with, else None."""
        code = event.get("code")
        if code not in ACCOUNT_REFUSALS or not session.runtime_name:
            return None
        return RuntimeUnavailable(session.runtime_name, str(event.get("error") or ""), code, event.get("params"))

    async def _said_of_account(self, stuck_on: RuntimeUnavailable) -> dict[str, Any]:
        """Return what goes on record beside the code of what a commission is stuck on: which account it is about, as a page names it."""
        more = dict(stuck_on.more) if stuck_on.code in ACCOUNT_REFUSALS else {}
        account_id = more.get("account")
        if not isinstance(account_id, str):
            return more
        name = ""
        driver = self._runtimes.driver_for(stuck_on.runtime)
        accounts = accounts_of(driver) if driver is not None else None
        if accounts is not None:
            try:
                name = (await accounts.account(stuck_on.runtime, account_id)).shown_name
            except AccountRefused:
                # It was removed: nothing is known of it any more.
                pass
        return {**more, "account": {"id": account_id, "name": name}}

    async def _end_what_it_started(self, commission_id: str) -> None:
        """End the task agents a commission that is over had started: they must not go on working for nobody.

        For any end: of a run (``_act_on_end``), at a landing, of the quota
        partway through (``_on_usage``), or of the usage the user allowed
        (``_wind_up_step``). How it ended is written by now, and the caller
        sees to its own session as it does once this returns (closes it, or,
        at a landing, waits for these to be gone from their runtime before
        what was changed is merged). These ends come once, so
        what the ledger is asked, and each one's stop, is tried again after
        a failure (``_looked``). Each by itself: one that cannot be stopped
        this moment does not leave the others at work, nor keep the
        commission's own session open; nor does a ledger that cannot say
        what it started (left open, the session would keep its place for a
        commission that is over, and the senders of its notes would hear
        nothing). One whose stop cannot be written, even asked again, is
        closed all the same: left open, it would go on working, and using
        requests, for a commission that is over (on record it stays at work,
        and can still be stopped). One whose stop is refused because it
        ended meanwhile, some other way, is not closed: its session is its
        own, and its own end lets it go. Every failure is logged and none is
        raised: no caller has anyone to hand it to (the runtime that asks
        ``_cb_budget`` takes a failure for room to go on, and would make the
        request it asked about; ``_pump_events`` would only log it).

        Not one whose work is done and waits in its git worktree for the
        user (held back, or not landed): it is stuck over that alone, and
        is done once the user has it landed. That is looked at as its stop
        is written (``_stopped_with_parent``), not read once before: one
        that comes to wait meanwhile is not missed, one taken up again
        meanwhile is not passed by, and a ledger that cannot be read does
        not make it look like none. Where its stop cannot be written at all,
        one that is stuck may be such a one, and is left as it is (it is not
        at work): as it stands then, read again (``_stands_stuck``).
        """
        what = "for a commission that is over"
        try:
            started = await self._looked(
                lambda: self._ledger.select(parent_id=commission_id, statuses=ACTIVE_STATUSES), what=what
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - its own session is closed all the same
            logger.warning("finding what commission %s started failed", commission_id, exc_info=True)
            return
        for child in started:
            try:
                moved = await self._looked(lambda child=child: self._stopped_with_parent(child.id), what=what)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - see below
                logger.warning("writing that commission %s stopped with its parent failed", child.id, exc_info=True)
                if await self._stands_stuck(child):
                    # Stuck, so not at work: it may be one whose changes wait in its worktree for
                    # the user, which cannot be told with the ledger as it is. It is left as it is.
                    continue
                # Else it is closed all the same.
            else:
                if moved is None:
                    # The user's decision on its worktree is being carried out this moment.
                    continue
                if not moved.applied and moved.commission is not None and moved.commission.status != "cancelled":
                    # It ended meanwhile, some other way, or its changes wait in its worktree for
                    # the user: its session is its own. (One that is gone from the ledger meanwhile
                    # is closed all the same: nothing is its own any more.)
                    continue
            try:
                # Asked again as well: stopping it reads and writes the ledger before its session
                # is closed (what it started in turn), and is safe to do twice.
                await self._looked(lambda child=child: self.abort(child.id), what=what)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the others are stopped all the same
                logger.warning("stopping commission %s with its parent failed", child.id, exc_info=True)

    async def _stands_stuck(self, child: Commission) -> bool:
        """Whether a task agent whose stop could not be written stands stuck now; as it was read where that cannot be told.

        Read again, once: taken up again since it was read (queued, or at
        work), it is to be stopped, and one that came to be stuck since is
        not. Where it cannot be read either, it is taken as it was read;
        gone from the ledger, it is not stuck.
        """
        try:
            current = await self._ledger.get(child.id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - taken as it was read
            logger.warning("reading commission %s again failed; it is taken as it was read", child.id, exc_info=True)
            return child.status == "blocked"
        return current is not None and current.status == "blocked"

    async def _stopped_with_parent(self, commission_id: str) -> Transition | None:
        """Write that a task agent stopped with its parent, unless its changes wait in its worktree for the user.

        Whether they do is looked at in the transaction that writes it
        (``Ledger.transition``'s ``unless_waiting_in_tree``): a worktree
        that comes to wait a moment before is not missed. None, with
        nothing written, while the user's decision on its worktree is
        carried out (``_decided_for``): the worktree may be on record as
        being landed by then, or be gone, with it not done yet. That is
        looked at each time this is asked, with nothing awaited before the
        write is asked for, and the user's decision is in hand
        (``_tree_in_hand``) before its worktree is written as being landed.
        A landing that writes how it ends this moment (``_landing_ends``,
        ``_nothing_more_said``) is waited for first, and it is looked at as
        that leaves it: left for the user, its worktree is on record as
        waiting before it is on record as stuck, and in between it is still
        at work; put down as done, it is over; and should the landing give
        way to more that was said to it, it is at work, and stopped. (What
        that landing writes waits, as it tells the parent, only for a
        landing of the parent's own; none of the ends this is asked from is
        within one.)

        Only one still under way is written (``only_from``): one that ended
        meanwhile is refused with nothing put on its record, as one that
        waits in its worktree is; one stopped already is refused as such.
        """
        await self._landing_end_written(commission_id)
        if commission_id in self._decided_for.values():
            return None
        return await self._ledger.transition(
            commission_id, "cancelled", reason="its parent finished", only_from=ACTIVE_STATUSES,
            unless_waiting_in_tree=True,
        )

    @staticmethod
    async def _looked(look: Callable[[], Awaitable[Any]], *, what: str = "at the end of a run") -> Any:
        """Read the ledger for what the end of a run means, asking again after a failure before giving up.

        The end of a run comes once. Given up on at the first failure to
        read, its commission would stay at work with nobody at it; the
        ledger is asked a few more times, a short while apart
        (``REST_LOOK_RETRY_DELAYS``), and only the last failure is the
        caller's. ``what`` says in the log what the ledger was read for.
        """
        from config.nekopower_settings import REST_LOOK_RETRY_DELAYS

        for delay in (*REST_LOOK_RETRY_DELAYS, None):
            try:
                return await look()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - asked again; the last failure is the caller's
                if delay is None:
                    raise
                logger.warning("reading the ledger %s failed; it is asked again", what, exc_info=True)
                await asyncio.sleep(delay)

    async def _on_error(self, session: _Session, event: dict[str, Any], refused: list[int]) -> None:
        """Act on a command the runtime refused; ``refused`` is what the text it refused had brought (``_refusal``)."""
        command = event.get("command")
        # What the runtime said, if it said anything: only that is passed on to
        # her as the error. The fallback is for the record.
        stated = str(event.get("message") or "")
        message = stated or "the runtime rejected the command"
        commission_id = session.commission_id
        if refused:
            # What the refused text was to hand over is pending again, and
            # the session is not tried again at once.
            from config.nekopower_settings import WAKE_HELD_RETRY_SECONDS

            session.refused_until = asyncio.get_running_loop().time() + WAKE_HELD_RETRY_SECONDS
            if not self._closed:
                await self._put_back(refused)
        if command in ("steer", "redirect"):
            held = session.held_end
            if held is not None and isinstance(held.get("inputs"), int) and held["inputs"] >= session.sent:
                # The run the refused text was to start never came: the
                # earlier run's end stands after all.
                session.held_end = None
                await self._on_ended(session, held)
            elif command == "steer" and held is None and session.awaiting_prompt and not session.run_ended:
                # The steer that was to wake a session waiting for an answer
                # was refused, so no run started: it is idle again, and an
                # answer kept for the end of that run is handed over now.
                session.run_ended = True
                if session.held_answer is not None:
                    answer, session.held_answer = session.held_answer, None
                    await self._deliver_answer(session, answer)
            return
        if command == "start":
            # The runtime reports a start it could not make here, not by
            # raising from ``start``.
            if session.refused_runtime:
                # A runtime's word on the session it did not open. It is left
                # alone for a while by whatever does not ask for it by name.
                refused, session.refused_runtime = session.refused_runtime, None
                awaited, session.start_refusal = session.start_refusal, None
                said = Said(message, event.get("code"), event.get("params"))
                if said.code not in ACCOUNT_REFUSALS:
                    # (What is the matter with one account says nothing of another, nor of it once the user saw to it.)
                    self._runtimes.refused(refused, message)
                if awaited is not None:
                    # Asked for by name: the start decides, and waits for this.
                    if not awaited.done():
                        awaited.set_result(said)
                    return
                # Another one takes the commission (``_start``), and why is on the record.
                await self._ledger.append_event(
                    commission_id,
                    "runtime_fallback",
                    {"wanted": refused, "runtime": self._runtimes.fallback_name, "reason": message},
                )
                return
            await self._fail(
                commission_id, f"the task agent could not be started: {message}", said="start", detail=stated, free=session.free
            )
            self._keep_unsent(session)
            await self._release(commission_id)
        elif command == "prompt":
            session.untaken_answer = None
            # Refused, so it is not in the transcript: what the user said
            # with it is kept, as when the start itself fails.
            # Counted back above: none taken means the work did not start.
            await self._fail(
                commission_id, message, said="run" if session.sent else "start", detail=stated, free=session.free
            )
            self._keep_unsent(session)
            await self._close_session(session)
        elif command == "close":
            # The session is gone already, for instance with its runtime process.
            if session.handing_back is not None and not self._closed:
                # A copy that was closed to hand its commission back: gone
                # is as good as closed (``_handed_back``).
                await self._handed_back(session)
                return
            if session.handing_over is not None and not self._closed:
                # A leader that was closed to hand its commission over:
                # likewise (``_handed_over``).
                await self._handed_over(session)
                return
            kept, session.held_answer = session.held_answer, None
            unloaded, session.unloaded_answer = session.unloaded_answer, None
            untaken, session.untaken_answer = session.untaken_answer, None
            if not await self._release_and_handoff_closed_answer(
                commission_id, kept=kept, unloaded=unloaded, untaken=untaken
            ):
                if (
                    not self._closed
                    and session.keep_notes
                    and not session.unloaded_for_wait
                    and self._notes.get(commission_id)
                ):
                    self._spawn(self._handoff_preserved_notes(commission_id))

    def _claim_answering_closed(self, commission_id: str) -> Callable[[Any], None]:
        """Claim ``commission_id`` in ``_answering_closed`` with a one-shot ref-counted release handle.

        Uses ``RefCountFence`` on ``_answering_closed_refs`` with an ``on_zero``
        discard from ``_answering_closed`` so an overlapping closed-answer handoff
        (for example, a freshly opened session accepting ``held_answer`` and closing
        before an earlier ``_answer_closed`` call unwinds ``_take_up_again``) neither
        drops the accepted answer nor lets the earlier caller clear the active fence.
        """
        self._answering_closed.add(commission_id)
        return RefCountFence(self._answering_closed_refs).acquire(
            commission_id,
            on_zero=lambda: self._answering_closed.discard(commission_id),
        )

    async def _release_and_handoff_closed_answer(
        self,
        commission_id: str,
        *,
        kept: str | None = None,
        unloaded: tuple[Any, ...] | None = None,
        untaken: str | None = None,
    ) -> bool:
        """Release a closing session slot and hand off any claimed answer with symmetric cleanup.

        Guarantees ``commission_id`` is removed from ``_answering_closed`` even if
        ``_release`` or ``_spawn`` raises or if the spawned handoff task is
        cancelled before entering ``_answer_closed`` / ``_answer_untaken``.
        """
        claimed = (kept is not None or unloaded is not None or untaken is not None) and not self._closed
        # Claimed synchronously before ``_release``, so an answer arriving
        # before it is handed on is refused rather than taking its place.
        release_claim = self._claim_answering_closed(commission_id) if claimed else None
        handoff: asyncio.Task[Any] | None = None
        try:
            await self._release(commission_id)
            if release_claim is None:
                return False
            if kept is not None:
                handoff = self._spawn(
                    self._answer_closed(commission_id, kept, claimed=True, release_claim=release_claim)
                )
            elif unloaded is not None:
                handoff = self._spawn(
                    self._answer_closed(
                        commission_id,
                        unloaded[0],
                        claimed=True,
                        release_claim=release_claim,
                        question_id=unloaded[1],
                        selected=unloaded[2],
                        replied_in_chat=unloaded[3],
                    )
                )
            else:
                handoff = self._spawn(
                    self._answer_untaken(commission_id, str(untaken), release_claim=release_claim)
                )
            handoff.add_done_callback(release_claim)
            return True
        except BaseException:
            if handoff is None and release_claim is not None:
                release_claim()
            raise

    async def _close_session(self, session: _Session) -> None:
        self._graceful_wind_up.pop(session.commission_id, None)
        runtime = self._runtime_of(session)
        if session.closing or runtime is None:
            return
        session.closing = True
        try:
            await runtime.close(session.session_id)
        except BaseException:
            # Not asked for after all: whoever tries again is not turned
            # away as if it were on its way.
            session.closing = False
            raise

    async def _fail(
        self, commission_id: str, reason: str, *, said: str, detail: str = "", free: bool = False,
        start_noted: bool | None = None, stops_seen: int | None = None, stuck_on: RuntimeUnavailable | None = None,
        at_work: bool = False,
    ) -> None:
        """End a commission as failed for a reason of the host's own.

        As stuck, not failed, with ``stuck_on``: the runtime it was asked to
        run in by name cannot take it, or the account it works with there
        has to be seen to (then also of one that was ``at_work``). Nothing
        was tried in its place, and it is for the user to say what is
        (``give_to_builtin``).

        ``reason`` is what goes on record, in English. ``said`` says what
        it was: ``quota`` (the task agent's model ran out of quota before a
        task agent was ever at work on it), ``quota_run`` (the same, once
        one was, now or before it was taken up again: part of the work may
        be done), ``start`` (the task agent
        could not start on it: nothing of it was taken), ``hostRestart``
        (what it ran in was restarted under it) or ``run`` (its run
        stopped on an error). A ``start`` or ``run`` whose error says the
        provider refused the model's API key, or that its account has no
        quota or balance left, is told as that (``model_key``,
        ``model_quota``): the user has to fix it, and is shown so in plain
        words; the keyboard-and-mouse and browser switches no longer ask the
        model beforehand, so this is where a wrong key first shows. Not with
        the built-in free key (``free``): there is no key or account of the
        user's to fix then, and the error is told as it came. Nor in a
        runtime that works on an account of its own: the key and the account
        set here are none of its. She is told that,
        in English, as the host tells a model what happened
        (``TASK_AGENT_FAILED_NOTICE``), with ``detail``, the error as it
        came, when there is one; the HUD renders the localized notice via
        ``ui_notice`` (``agent.hudNotice.taskFailed.*``), with English fallback
        ``TASK_AGENT_FAILED_FALLBACK_EN``. Where a commission filed for another
        session's note could not start and never took the note, both say
        besides that the note is tried again by itself and how that is
        stopped (``TASK_AGENT_FAILED_NOTE_AGAIN``). Running out of quota is nothing she
        can do anything about there and then: she is not woken for it and
        nothing is shown (``quiet``), and the frontend has its own notice of
        the quota. A task agent that started the commission is told the
        reason on record: that is not for the user.
        """
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.runtime.model import model_failure_kind

        # (Before the ledger is read: everything may be stopped while that is awaited, and a
        # start that failed before the stop is not noted after it. From whoever calls where
        # it waited for something before this, with no place taken to tell by: ``submit``.)
        if stops_seen is None:
            stops_seen = self._starts_forgotten
        commission = await self._ledger.get(commission_id)
        again = False
        if said == "start" and commission is not None and commission.session_id:
            if start_noted is None:
                # (Not noted by whoever calls: ``_start`` notes it before it awaits anything.)
                live = self._sessions.get(commission_id)
                start_noted = self._start_failed(
                    commission.session_id, live.stops_seen if live is not None else stops_seen
                )
            # Filed for a note, and its session never took the message that brings the note:
            # the note waits again and has another commission filed for it after a pause
            # (``_start_failed``). She and the user are told so, and how to have it stopped.
            # (Not after a stop of everything, which dropped the note.)
            if start_noted and commission.source == "session":
                try:
                    again = await self._ledger.opened_in(commission.id, commission.session_id) is None
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - only what is said of it: the failure is written all the same
                    # Not known whether the note waits again: nothing is said of another try.
                    logger.warning("reading whether a commission filed for a note took it failed", exc_info=True)
        own = commission is not None and self._on_own_account(commission.runtime)
        if said in ("start", "run") and detail and not free and stuck_on is None and not own:
            said = model_failure_kind(detail) or said
        told, shown, ui_notice = reason, None, None
        if commission is not None and commission.parent_id is None:
            error = texts.TASK_AGENT_FAILED_ERROR.format(detail=detail) if detail else ""
            told = (
                texts.TASK_AGENT_FAILED_NOTICE.format(why=texts.TASK_AGENT_FAILED_WHY[said])
                + (texts.TASK_AGENT_FAILED_NOTE_AGAIN if again else "")
                + error
            )
            if said not in _QUIET_FAILURES:
                from config import TASK_ERROR_MAX_TOKENS
                from utils.tokenize import truncate_to_tokens

                words = texts.TASK_AGENT_FAILED_FALLBACK_EN
                hud_detail = truncate_to_tokens(detail, TASK_ERROR_MAX_TOKENS) if detail else ""
                shown = (
                    words[said]
                    + (words["again"] if again else "")
                    + (words["error"].format(detail=hud_detail) if hud_detail else "")
                )
                parts: list[dict[str, Any]] = [
                    {"key": f"agent.hudNotice.taskFailed.{said}", "fallback": words[said]}
                ]
                if again:
                    parts.append({"key": "agent.hudNotice.taskFailed.again", "fallback": words["again"]})
                if hud_detail:
                    parts.append(
                        {
                            "key": "agent.hudNotice.taskFailed.error",
                            "params": {"detail": hud_detail},
                            "fallback": words["error"].format(detail=hud_detail),
                        }
                    )
                ui_notice = {"parts": parts}
        if stuck_on is not None:
            if commission is not None and commission.status in ("failed", "blocked"):
                # Taken up again after it failed of something else, or was stuck before: what it is
                # stuck on now is on record and told, which a commission that is over goes back for.
                await self._ledger.transition(commission_id, "queued", reason="taken up again")
            # Before its status: whoever reads that it is stuck finds on what.
            await self._ledger.append_event(
                commission_id,
                "runtime_unavailable",
                {
                    "wanted": stuck_on.runtime, "reason": str(stuck_on.reason), "code": stuck_on.code,
                    **await self._said_of_account(stuck_on), **({"at_work": True} if at_work else {}),
                },
            )
        await self._end(
            commission_id,
            "failed" if stuck_on is None else "blocked",
            reason=reason,
            text=told,
            shown=shown,
            ui_notice=ui_notice,
            quiet=said in _QUIET_FAILURES,
            result_summary=self._summary(told),
        )

    def _start_failed(self, session_id: str, stops_seen: int | None = None) -> bool:
        """Note that a start in a session failed: a commission is not filed at once for the notes that wait for it.

        Returns whether it was noted. ``stops_seen`` is how often
        everything had been stopped when the place of that start was
        taken (``_Session.stops_seen``): where it was stopped again
        since, the start is one of before the stop, which dropped the
        notes and the pauses (``forget_failed_starts``), and is not
        noted. None where that is not known.

        What a wake request brought to a commission that could not start
        is pending again, for whatever its session is at next
        (``_keep_unsent``), and with nothing under way there a commission
        is filed for it (``_file_for_notes``). Whatever kept the first
        from starting keeps that one from it too, as a rule: filed at
        once, each would fail and have the next filed, with a request
        counted against the quota and a report to her every time. So the
        next is filed after a pause that doubles with every start that
        fails in a row (from ``OUTBOX_RETRY_BASE_SECONDS`` up to
        ``WAKE_FAILED_RETRY_MAX_SECONDS``, as for a handing over that
        failed), until the session takes a text (``_on_taken``) or the
        user stops everything (``forget_failed_starts``).
        """
        from config.nekopower_settings import OUTBOX_RETRY_BASE_SECONDS, WAKE_FAILED_RETRY_MAX_SECONDS

        if stops_seen is not None and stops_seen != self._starts_forgotten:
            return False
        failures = self._starts_failed.get(session_id, (0, 0.0))[0] + 1
        pause = min(OUTBOX_RETRY_BASE_SECONDS * (2 ** min(failures - 1, 30)), WAKE_FAILED_RETRY_MAX_SECONDS)
        self._starts_failed[session_id] = (failures, asyncio.get_running_loop().time() + pause)
        logger.warning(
            "a start in session %s failed (%d in a row); a commission is filed for what waits for it in %.0f s at the earliest",
            session_id, failures, pause,
        )
        return True

    def forget_failed_starts(self) -> None:
        """Forget the starts that failed in sessions: what next waits for one has a commission filed for it without a pause.

        For a stop of everything (``NekoPowerHost.stopping_everything``).
        The user is told that it drops a note that is tried again and
        again; whatever is written to that session after it is new, and
        is neither kept waiting out a pause that had grown to an hour
        nor counted on from the failures before the stop. A start that
        was under way when everything was stopped, and fails after it,
        is not noted either (``_start_failed``).
        """
        self._starts_forgotten += 1
        self._starts_failed.clear()

    def _wait_after_failed_starts(self, session_id: str) -> float:
        """Return how long a commission is not yet filed for a session's notes after starts that failed in it; 0 when it may be."""
        failed = self._starts_failed.get(session_id)
        if failed is None:
            return 0.0
        return max(failed[1] - asyncio.get_running_loop().time(), 0.0)

    async def _collect_report_media_artifacts(
        self,
        commission: Commission,
        *,
        text: str,
        explicit_paths: Sequence[str] = (),
        extra_allowed_roots: Sequence[str] = (),
        ephemeral_roots: Sequence[str] = (),
    ) -> tuple[list[dict[str, Any]], str]:
        """Collect what a finished commission's report hands over: its images, then its other files.

        The second value is the note for whom the images are shown to in the
        chat. The files are the agency page's to show, so nothing is said of
        them; where they take too long or cannot be read, the images go on
        without them.
        """
        explicit = [str(item).strip() for item in explicit_paths if isinstance(item, str) and item.strip()]
        if not explicit and "![" not in (text or ""):
            return [], ""
        from pathlib import Path

        from config.nekopower_settings import (
            TASK_AGENT_HANDED_MAX_COUNT,
            TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS,
        )
        from nekopower.host.handed_files import acollect_handed_files
        from nekopower.host.media_artifacts import acollect_media_artifacts

        # The caller waits that long for all of it. (Less than that, or it would be let go of before the images are had.)
        by = asyncio.get_running_loop().time() + TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS * 0.8

        async def _best_effort_ledger_read(label: str, reader: Callable[[], Awaitable[Any]]) -> Any:
            for attempt in range(2):
                try:
                    return await reader()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - best-effort root lookup; fall back to commission paths
                    if attempt == 0:
                        await asyncio.sleep(0.05)
                        continue
                    logger.warning(
                        "reading %s for commission %s media artifacts failed; continuing with fallback roots",
                        label,
                        commission.id,
                        exc_info=True,
                    )
            return None

        try:
            roots: list[Path] = []
            ephemeral: list[Path] = [Path(item) for item in ephemeral_roots if isinstance(item, str) and item.strip()]
            durable_outputs: Path | None = None
            has_session_dir = False
            has_workdir = False
            if commission.session_dir:
                durable_outputs = Path(commission.session_dir) / "outputs"
                roots.append(durable_outputs)
                has_session_dir = True
            if commission.workdir:
                roots.append(Path(commission.workdir))
                has_workdir = True
            if commission.session_id:
                kept_session = await _best_effort_ledger_read(
                    "session", lambda: self._ledger.get_session(commission.session_id)
                )
                if kept_session is not None:
                    if kept_session.session_dir:
                        sess_outputs = Path(kept_session.session_dir) / "outputs"
                        if durable_outputs is None:
                            durable_outputs = sess_outputs
                        roots.append(sess_outputs)
                        has_session_dir = True
                    if kept_session.workdir:
                        roots.append(Path(kept_session.workdir))
                        has_workdir = True

            for item in extra_allowed_roots:
                if isinstance(item, str) and item.strip():
                    roots.append(Path(item))

            tree_of = getattr(self, "_tree_of", None)
            if isinstance(tree_of, dict):
                tree_id = tree_of.get(commission.id)
                if tree_id:
                    row = await _best_effort_ledger_read("tree", lambda: self._ledger.get_tree(tree_id))
                    if row is not None:
                        # Authorize only the project's workdir inside the worktree (never the whole
                        # repository root ``row.path``, which may hold unrelated sibling directories).
                        # Keep both paths in ``ephemeral`` so authorized worktree artifacts are staged.
                        if row.workdir:
                            roots.append(Path(row.workdir))
                            ephemeral.append(Path(row.workdir))
                        if row.path:
                            ephemeral.append(Path(row.path))

            if not has_session_dir or not has_workdir:
                def _host_fallback_roots() -> tuple[Path | None, list[Path]]:
                    extra: list[Path] = []
                    fallback_outputs: Path | None = None
                    with contextlib.suppress(ValueError):
                        # Invalid commission/project path tokens: skip derived fallback roots.
                        if not has_session_dir:
                            fallback_outputs = self._paths.session_dir(commission.id, commission.project) / "outputs"
                            extra.append(fallback_outputs)
                        if not has_workdir:
                            extra.append(self._paths.work_dir(commission.id, commission.project))
                    return fallback_outputs, extra

                fallback_outputs, fallback_extra = await asyncio.to_thread(_host_fallback_roots)
                if durable_outputs is None:
                    durable_outputs = fallback_outputs
                roots.extend(fallback_extra)

            stage_dir = (durable_outputs / ".report_media") if durable_outputs is not None else None
            collected = await acollect_media_artifacts(
                explicit_paths=explicit,
                text=text,
                allowed_roots=roots,
                ephemeral_roots=ephemeral,
                stage_dir=stage_dir,
                stage_root=durable_outputs,
            )
            made = collected.to_payload_list()
            if explicit:
                try:
                    async with asyncio.timeout_at(by):
                        files, refused = await acollect_handed_files(
                            explicit_paths=explicit,
                            allowed_roots=roots,
                            ephemeral_roots=ephemeral,
                            stage_dir=stage_dir,
                            stage_root=durable_outputs,
                            max_count=TASK_AGENT_HANDED_MAX_COUNT - len(made),
                        )
                    made.extend(file.to_dict() for file in files)
                    if refused:
                        # (Not by name: a path says where the user keeps things.)
                        logger.info(
                            "commission %s: %d of what its report names were not taken as files (%s)",
                            commission.id, len(refused), ", ".join(sorted({why for _raw, why in refused})),
                        )
                except Exception as exc:  # noqa: BLE001 - TimeoutError too: the images and the report go on
                    logger.warning(
                        "collecting the files of commission %s failed; continuing without them (exc_type=%s)",
                        commission.id, type(exc).__name__,
                    )
            return made, collected.output_hint
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - media collection must never abort terminal status + text report
            logger.warning(
                "collecting report media artifacts for commission %s failed; continuing without media",
                commission.id,
                exc_info=True,
            )
            return [], ""

    async def _end(
        self,
        commission_id: str,
        target: str,
        *,
        reason: str,
        text: str,
        shown: str | None = None,
        ui_notice: dict[str, Any] | None = None,
        quiet: bool = False,
        report_cancelled: bool = False,
        suggested_delivery: Any = None,
        report_artifacts: Sequence[str] = (),
        report_allowed_roots: Sequence[str] = (),
        ephemeral_roots: Sequence[str] = (),
        has_diff: bool = False,
        landed_files_count: int = 0,
        highlights: Sequence[str] = (),
        preserve_archive_full_result: bool = False,
        unless: Callable[[], bool] | None = None,
        hold: bool = False,
        **values: Any,
    ) -> bool:
        """Move a commission to a final status and tell whoever commissioned it.

        A report to her is stored in the same transaction as the status
        change, so a crash in between cannot leave a finished commission
        that is never reported. A parent task agent is told after the change.
        ``text`` is what she, or the parent, is told; ``shown``, what the
        HUD shows instead, when that differs. ``quiet``: she is not woken
        for it but told later (passive: with the user's next turn in a text
        chat, at the next session swap in a voice chat), and nothing is
        shown.
        Returns whether the change was made.

        ``unless`` is asked once the commission is read, which may take a
        while (it is asked again where it cannot be read): where it says
        so, nothing is changed. For the end of a run that leaves its
        commission done, which is not to end it under a run that began in
        that while.

        ``hold``: from that look until the change is written, what is said
        to the commission waits (``_nothing_more_said``), and goes by how
        it stands then. Said in between and sent on, it would start a run
        that the end closes. A landing's own ends are within its hold
        already and are not given one; held again within it, it is let go
        once both are through.
        """
        # Asked again where it cannot be read this moment: given up on at
        # once, a run that is over would leave its commission at work.
        commission = await self._looked(lambda: self._ledger.get(commission_id))
        if commission is None:
            return False
        if unless is not None and unless():
            return False
        from nekopower.host.handed_files import is_file_entry

        report = None
        media_artifacts: list[dict[str, Any]] = []
        output_hint = ""
        if target != "cancelled" and (text or report_artifacts):
            from config.nekopower_settings import TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS

            try:
                async with asyncio.timeout(TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS):
                    media_artifacts, output_hint = await self._collect_report_media_artifacts(
                        commission,
                        text=text,
                        explicit_paths=report_artifacts,
                        extra_allowed_roots=report_allowed_roots,
                        ephemeral_roots=ephemeral_roots,
                    )
            except TimeoutError:
                logger.warning(
                    "collecting report media artifacts for commission %s timed out after %.1fs; continuing without media",
                    commission_id,
                    TASK_AGENT_MEDIA_ARTIFACT_COLLECT_TIMEOUT_SECONDS,
                )
                media_artifacts, output_hint = [], ""
        if commission.parent_id is None and (target != "cancelled" or report_cancelled):
            # A stop normally has a caller's report. A PR closing on GitHub has none.
            # The commission's own setting decides; the task agent's wish is the fallback.
            # One that nobody dispatched (it was filed for a note from
            # another session) is told with her next turn unless its task
            # agent asks otherwise: nobody is waiting to hear of it.
            unasked = "passive" if commission.source == "session" else "proactive"
            delivery = commission.delivery or (
                suggested_delivery if suggested_delivery in ("proactive", "passive", "silent") else unasked
            )
            if quiet and delivery != "silent":
                delivery = "passive"
            # The chat shows images only. The other files are in the archive, for the agency page.
            images = [item for item in media_artifacts if not is_file_entry(item)]
            report_media = None if (quiet or delivery == "silent") else (images or None)
            report_output_hint = "" if (quiet or delivery == "silent") else output_hint
            archive_has_plan = False
            archive_has_diff = bool(has_diff)
            try:
                existing_archive = await self._ledger.get_commission_archive(commission_id)
                if existing_archive is not None:
                    archive_has_plan = bool(existing_archive.plan_copy)
                    archive_has_diff = archive_has_diff or bool(existing_archive.diff_relpath)
            except Exception:  # noqa: BLE001 - best-effort archive hint
                pass
            if unless is not None and unless():
                return False
            report = self._reporter.task_result_report(
                commission,
                channel=CHANNEL_TASK_AGENT,
                success=target == "done",
                summary=text,
                shown=shown,
                ui_notice=ui_notice,
                detail=text,
                error_message=text if target == "failed" else "",
                status=_STATUS_TO_REPORT.get(target, target),
                source_kind="task_agent",
                source_name=commission.title,
                delivery_mode=delivery,
                visibility=[] if quiet else None,
                media_artifacts=report_media,
                output_hint=report_output_hint,
                highlights=list(highlights) if highlights else None,
                has_diff=archive_has_diff,
                has_plan=archive_has_plan,
                landed_files_count=landed_files_count,
            )
        elif unless is not None and unless():
            return False
        # Capture external taint before transition notifies _on_commission_change
        # (which clears the child's own commission-level taint entry on done/cancelled).
        child_tainted = commission_id in self._tainted_commissions or bool(
            commission.session_id and commission.session_id in self._tainted_sessions
        )
        # (Nothing is awaited between ``unless`` and here.)
        # Preservation of an existing archived full_result is enforced atomically
        # inside Ledger.transition's SQLite transaction via preserve_archive_full_result.
        with self._nothing_more_said(commission_id) if hold else contextlib.nullcontext():
            moved = await self._reporter.transition(
                commission_id,
                target,
                reason=reason,
                report=report,
                archive_full_result=text if text else None,
                archive_artifacts=media_artifacts or None,
                preserve_archive_full_result=preserve_archive_full_result,
                **values,
            )
        if not moved.applied or moved.commission is None:
            return False
        if moved.commission.parent_id is not None:
            await self._tell_parent(
                moved.commission, _STATUS_TO_REPORT.get(target, target), text, child_tainted=child_tainted
            )
        return True

    async def _tell_parent(
        self, commission: Commission, status: str, text: str, *, child_tainted: bool = False, noted: bool = False
    ) -> None:
        """Hand what a task agent came to on to the one that started it; ``noted`` where that is on record with that one already."""
        from pathlib import Path
        import secrets

        from config.nekopower_settings import TASK_AGENT_CHILD_RESULT_MAX_TOKENS
        from config.prompts import prompts_nekopower as runtime_texts
        from config.prompts import prompts_nekopower_sessions as words
        from nekopower.runtime.tools.base import SpillStore
        from utils.tokenize import count_tokens, truncate_to_tokens

        parent_id = str(commission.parent_id)
        if self._heard_of_inspection(commission, status, text):
            # An inspector the host started before a landing: the host acts
            # on what it found (``tree_work.py``), and nobody is told as such.
            return

        # (A task agent says nothing to the one that started it before this: it has no tool
        # to, so what it hands back is never something that one was sent already.)
        raw_text = str(text or "")

        async def _format_child_body(empty_placeholder: str) -> str:
            body = raw_text
            if not body.strip():
                return empty_placeholder
            if count_tokens(body) > TASK_AGENT_CHILD_RESULT_MAX_TOKENS:
                saved_path: str | None = None
                # Spill into the PARENT session's outputs/ directory so the parent
                # can read it without hitting an outside_read permission prompt.
                # Skip disk spill for ``ask`` answers whose delivery still awaits
                # ``receive_answer`` authorization so refused text never lands in
                # the parent's readable outputs directory.
                pdir: str | None = None
                if commission.source != "ask":
                    try:
                        parent_commission = await self._ledger.get(parent_id)
                        if parent_commission is not None and parent_commission.session_id:
                            kept_parent = await self._ledger.get_session(parent_commission.session_id)
                            pdir = kept_parent.session_dir if kept_parent is not None else None
                    except Exception:  # noqa: BLE001 - best-effort spill
                        pdir = None
                if pdir:
                    def _spill_child() -> str | None:
                        root = Path(pdir)
                        if not root.is_dir():
                            return None
                        saved = SpillStore(root / "outputs").save(
                            f"child-{commission.name or commission.id}", body
                        )
                        return str(saved) if saved is not None else None

                    try:
                        saved_path = await asyncio.to_thread(_spill_child)
                    except OSError:
                        logger.warning(
                            "task agent %s: saving oversized child output failed; delivering truncated text",
                            commission.id,
                            exc_info=True,
                        )
                        saved_path = None
                if saved_path is not None:
                    total_bytes = len(body.encode("utf-8", errors="replace"))
                    sample = runtime_texts.spill_notice(total_bytes, saved_path)
                    head_budget = max(64, TASK_AGENT_CHILD_RESULT_MAX_TOKENS - count_tokens(sample) - 8)
                    kept_head = truncate_to_tokens(body, head_budget)
                    omitted = max(0, total_bytes - len(kept_head.encode("utf-8", errors="replace")))
                    body = f"{kept_head}\n\n{runtime_texts.spill_notice(omitted, saved_path)}"
                else:
                    body = truncate_to_tokens(body, TASK_AGENT_CHILD_RESULT_MAX_TOKENS)
            if status in ("failed", "cancelled"):
                body = (
                    f"[WARNING: this child task agent ended as {status} and did NOT finish; "
                    f"any output below is PARTIAL and unverified.]\n{body}"
                )
            return body

        # What another task agent wrote, like a note from another session:
        # the host says whose it is, and frames it so that nothing in it
        # reads as words of the host or of the user.
        nonce = secrets.token_hex(8)
        # Brought to one that stands at a question it put to the user with a report, it is
        # told that this is no answer to that: it gets a turn by it all the same.
        asks = self._sessions.get(parent_id)
        waits = words.NOT_THE_USERS_ANSWER if asks is not None and asks.awaiting_prompt else ""
        if commission.source == "ask":
            # The answer of a copy of another session: named by that session,
            # and handed on as no word of the user's, whichever way it goes
            # (sent at once, kept for when the asker is started, or taking
            # it up again). Carry taint directly on the envelope so queued or
            # resumed answers never lose it under backlog.
            asked_name, asked_from_dialogue = await self._asked_source(commission)
            answer_env = _Unsaid(
                words.frame(
                    words.ASK_ANSWER_FRAME.format(name=asked_name, status=status, nonce=nonce)
                    + waits,
                    await _format_child_body(words.ASK_ANSWER_NOTHING),
                    nonce,
                ),
                parent_id,
            )
            if child_tainted:
                answer_env.tainted = True  # type: ignore[attr-defined]
            if asked_from_dialogue:
                answer_env.from_dialogue = True  # type: ignore[attr-defined]
            message: str = answer_env
        else:
            message = words.frame(
                words.CHILD_RESULT_FRAME.format(name=commission.name or commission.id, status=status, nonce=nonce)
                + waits,
                await _format_child_body(words.CHILD_RESULT_NOTHING),
                nonce,
            )
        while True:
            try:
                # Asked again a few times where it cannot be read this moment.
                stands = await self._looked(
                    lambda: self._ledger.get(parent_id), what="for whether the parent of a task agent is over"
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - handed on as ever where it cannot be told
                # Not known to be over: handed on. Held back, the result of one
                # that is at work would be lost, which is worse than a turn of
                # one that is over, which the close of its session cuts short.
                stands = None
            if stands is not None and stands.status in ENDED_STATUSES:
                # Over (stopped, or its run ended done, failed or blocked): its
                # session is about to be closed, if it is not yet, the task
                # agents it started are stopped, and nothing waits for the
                # result any more. Steered in, it would start a turn of a
                # commission that is over. (Nothing is awaited from here to
                # where it would be handed on.)
                return
            if parent_id in self._landing_ends:
                # A landing is putting the parent down as done this moment: looked at again once
                # that is written, as what the user says to it is (``tell``).
                await self._landing_end_written(parent_id)
                await self._tell_parent(commission, status, text, child_tainted=child_tainted, noted=noted)
                return
            if noted or commission.source == "ask":
                break
            # That takes a moment, in which the parent may be stopped: looked at once more after it.
            await self._note_child_result(parent_id, commission, status, raw_text)
            noted = True
        propagate_direct = child_tainted and commission.source != "ask"
        if isinstance(message, _Unsaid):
            outbound: str = message
        else:
            outbound = self._TaintedNote(message) if propagate_direct else _NonHumanNote(message)
        parent = self._sessions.get(parent_id)
        if parent is None:
            await self._wake_closed_parent(parent_id, outbound)
            return
        if not parent.ready:
            # Its session is being started (taken up again by an earlier
            # result, say): this one follows its first work, keeping its
            # taint bound to the message until the runtime accepts delivery.
            self._notes.setdefault(parent_id, []).append(outbound)
            return
        runtime = self._runtime_of(parent)
        if runtime is None:
            return
        # Before the parent's next model request, so a parent that waits for
        # its task agents sees the result as soon as it looks; an idle parent is
        # started by it. Child results are never human user input (human=False).
        if not await self._send_text(runtime, parent, "steer", outbound, human=False, keep=True):
            await self._wake_closed_parent(parent_id, outbound)

    async def _note_child_result(self, parent_id: str, child: Commission, status: str, text: str) -> None:
        """Put what a task agent handed back on record with the one that started it, for the journal of that one's session."""
        from nekopower.host.journal.entries import CHILD_RESULT, PREVIEW_UNITS
        from nekopower.host.journal.text import head

        done = status == "completed"
        said = head(text, PREVIEW_UNITS) if text.strip() else ""
        try:
            # By the name its session goes by, as on the call that started it.
            kept = await self._ledger.get_session(child.session_id) if child.session_id else None
            await self._ledger.append_event(parent_id, "notice", {
                "code": CHILD_RESULT, "level": "info" if done else "warn",
                "params": {
                    "name": (kept.name if kept is not None else child.name) or child.id, "session_id": child.session_id or "",
                    "runtime": child.runtime or "", "status": "done" if done else status,
                },
                **({"detail": said} if said else {}),
            })
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it is for the pages; the result is handed on all the same
            logger.warning("noting what a task agent handed back failed", exc_info=True)

    async def _wake_closed_parent(self, parent_id: str, message: str) -> bool:
        """Take up again a working parent whose idle session was closed, a child's result its next work.

        A parent that ended its run while its task agents worked is idle, and an
        idle runtime closes idle sessions after a while. The result then
        queues it to be started again where its transcript ends.
        """
        return await self._wake_working(
            parent_id, message, reason="its idle session was closed; a result takes it up again", human=False
        )

    async def _wake_working(
        self, parent_id: str, message: str, *, reason: str, handed: bool = False, human: bool = True
    ) -> bool:
        """Take up again a commission that is ``working`` with no session open in a runtime, ``message`` its next work.

        Not one its leader is handing over (``_said_while_handed``), but
        for what hands it over itself (``handed``): until it is the other
        task agent's, whatever else would take it up would start it where
        it was. What a wake brings then waits, as below; anything else
        (what a task agent it started hands back, an answer sent anew) is
        kept with what the user said meanwhile, and goes to the other
        task agent after the leader's brief.

        Such a commission waits for something: for task agents it started
        (``_wake_closed_parent``), or, resting, for what it asked to be
        woken for (``hand_over``). It is queued and started where its
        transcript ends, as soon as a place and its session are free.
        Returns whether the message is on its way to it: handed over, or
        going along with the work it is about to be given.
        """
        def _propagate_found_taint() -> None:
            if isinstance(message, _Found) and parent_id in self._tainted_commissions:
                target_sid = self._session_of.get(parent_id)
                if target_sid:
                    self._mark_tainted(parent_id, session_id=target_sid)

        if not human and not isinstance(message, (_Handed, _Unsaid, _Found, _NonHumanNote)):
            message = _NonHumanNote(message)

        if parent_id in self._said_while_handed and not handed:
            if isinstance(message, _Handed):
                return False
            self._said_while_handed[parent_id].append(message)
            _propagate_found_taint()
            return True
        while not self._closed:
            current = self._sessions.get(parent_id)
            starting = parent_id in self._taking_up and (current is None or not current.ready and not current.closing)
            if parent_id in self._queue or parent_id in self._requeueing or starting:
                # Already on its way back: this result goes along with it.
                self._notes.setdefault(parent_id, []).append(message)
                _propagate_found_taint()
                return True
            parent = await self._ledger.get(parent_id)
            if parent is None or parent.route != "task_agent" or parent.status != "working":
                return False
            if not await self._know_session(parent_id):
                return False
            session = self._sessions.get(parent_id)
            woken = isinstance(message, _Handed)
            if woken and not self._is_switched_on():
                # What a wake brings starts no work with NekoPower switched off
                # (switched off while this was awaited): it waits (``hand_over``).
                return False
            closing_answer = isinstance(message, _Unsaid) and session is not None and session.closing
            if session is not None and session.ready and not closing_answer and self._runtime_of(session) is not None:
                if woken and (session.awaiting_prompt or (session.question is not None and not session.question.done())):
                    # It came back while the ledger was read, and came to wait
                    # for its user: what a wake brings waits until that is
                    # settled, as it does in ``hand_over``, and does not set it
                    # to work with its question open.
                    return False
                # It came back, and was given its work, while the ledger was read.
                msg_human = human and not isinstance(message, (_Handed, _Unsaid, _Found, _NonHumanNote))
                if await self._send_text(self._runtime_of(session), session, "steer", message, human=msg_human, keep=True):
                    _propagate_found_taint()
                    return True
                # Its run or runtime changed during admission. Look up the owner again.
                continue
            break
        else:
            return False
        if (session is not None and not closing_answer) or parent_id in self._queue or parent_id in self._requeueing:
            # It is on its way back: this goes along with its work.
            self._notes.setdefault(parent_id, []).append(message)
            _propagate_found_taint()
            return True
        with ActiveSetFence(self._requeueing).hold(parent_id):
            moved = await self._ledger.transition(parent_id, "queued", reason=reason)
        if not moved.applied:
            # Not queued after all (it was stopped meanwhile, say).
            self._settle_hold_of(parent_id)
            return False
        if self._closed:
            await self._ledger.transition(parent_id, "failed", reason=_SHUT_DOWN_REASON)
            return False
        self._resume[parent_id] = message
        _propagate_found_taint()
        if parent_id not in self._queue:
            self._queue.append(parent_id)
        if len(self._sessions) < self.limit:
            self._spawn(self._start_next())
        return True
