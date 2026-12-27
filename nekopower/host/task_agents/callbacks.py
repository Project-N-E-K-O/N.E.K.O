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

"""Host callback handlers, permission gating, user questions, reports, lessons, and web search.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import json
import os
import unicodedata
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nekopower.host.ledger import Commission
from nekopower.runtime.permissions import is_inside, lies_within, real_path
from nekopower.host.permissions import (
    CHOICES,
    DENIED_BY_SETTINGS,
    GrantScope,
    SPACE_COMMAND,
    PermissionAsk,
    PermissionDecision,
)
from nekopower.host.plugin_runs import audited_run_entry
from nekopower.host.preferences import feedback_text
from nekopower.runtime_drivers import plugin_command_owner
from .types import (
    logger,
    WEB_SEARCH_PLUGIN_ID,
    WEB_SEARCH_ENTRY_ID,
    _WEB_SEARCH_PARALLEL,
    _ADDRESSED_KINDS,
    _search_queries,
    _SessionAction,
    _Session,
    _may_be_a_record,
    answer_words,
    answered_words,
    build_answers,
    format_permission_note,
    normalize_permission_note,
    within_grounding_budget,
)


class CallbacksMixin:
    """Permission, question, report, lesson, and web-search callback methods."""

    async def _ask(
        self, commission_id: str, question: dict[str, Any], *, at_answer: Callable[[], None] | None = None,
        direct: _Session | None = None, allow_unload: bool = False, call_id: str = "",
    ) -> dict[str, Any]:
        """Put a question to the user and wait for the answer.

        The commission is ``waiting_user`` meanwhile and ``working`` again
        afterwards. ``at_answer`` is done the moment the answer to this
        question is in (``answer``), with nothing awaited before: this
        gets to go on only a while later. ``call_id`` is the number of the
        call of the tool that asks, which has the answer once that is over
        (``_Session.handed``); until then it is still to be said.
        """
        session = direct or self._sessions.get(commission_id)
        if session is None:
            raise RuntimeError("the commission has no session to ask for")
        async with session.ask_lock:
            future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            # Which question this is, for whoever reads a sentence as
            # its answer: by the time the answer is handed in, another
            # question may wait in its place (``answer``).
            question = {**question, "id": uuid.uuid4().hex}
            moved = await self._ledger.transition(
                commission_id,
                "waiting_user",
                reason="waiting for the user",
                # Only one at work asks so: a queued one is asked about by ``_ask_beside`` alone
                # (a session on its way out, whose commission was queued again meanwhile, is
                # refused as it was before a queued commission could wait for the user at all).
                only_from=("working",),
                pending_question=json.dumps(question, ensure_ascii=False),
            )
            if not moved.applied or moved.commission is None:
                raise RuntimeError(f"the commission cannot wait for the user ({moved.refusal})")
            session.question, session.at_answer, session.question_id, session.asks = future, at_answer, question["id"], question
            if direct is None and allow_unload and question.get("kind") == "questions":
                self._schedule_wait_unload(commission_id, session, question["id"])
            try:
                await self._reporter.question(moved.commission, question)
                answer = await future
                await self._note_tool_answer(commission_id, question, answer)
                return answer
            finally:
                self._cancel_wait_unload(commission_id)
                given = [session.answered] if session.answered is not None else []
                session.question, session.at_answer, session.asks, session.answered = None, None, {}, None
                if session.question_id == question["id"]:
                    # (Not what a report asked meanwhile, should there be one.)
                    session.question_id = ""
                # (Before anything else here may fail: that call's end says what became of it either way.)
                session.handed += [(call_id, word) for word in given]
                # Back to working only from waiting: a commission stopped,
                # unloaded for idle wait, or failed stays as it is.
                if not session.unloaded_for_wait:
                    await asyncio.shield(
                        self._ledger.transition(
                            commission_id, "working", reason="the user answered", only_from=("waiting_user",)
                        )
                    )

    def _schedule_wait_unload(self, commission_id: str, session: _Session, question_id: str) -> None:
        """Schedule unloading an idle waiting_user runtime session after AFK timeout (MULTI-09)."""
        from config import nekopower_settings as settings

        self._cancel_wait_unload(commission_id)
        delay = float(getattr(settings, "ASK_USER_UNLOAD_AFTER_SECONDS", 0.0) or 0.0)
        if delay <= 0:
            return

        def _fire() -> None:
            self._wait_unload_timers.pop(commission_id, None)
            self._spawn(self._unload_idle_waiter(commission_id, session, question_id))

        self._wait_unload_timers[commission_id] = asyncio.get_running_loop().call_later(delay, _fire)

    def _cancel_wait_unload(self, commission_id: str) -> None:
        timer = self._wait_unload_timers.pop(commission_id, None)
        if timer is not None:
            timer.cancel()

    async def _unload_idle_waiter(self, commission_id: str, session: _Session, question_id: str) -> None:
        """Unload a long-waiting ask_user runtime session when no background jobs/monitors/children are active."""
        from nekopower.host.ledger import ACTIVE_STATUSES

        def _has_active_bg() -> bool:
            live = self._runtimes.live_view(session.session_id)
            return live.background_activity() if live is not None else session.waking_jobs > 0

        if (
            self._closed
            or self._sessions.get(commission_id) is not session
            or session.closing
            or session.question_id != question_id
            or session.question is None
            or session.question.done()
            or _has_active_bg()
        ):
            return
        # Never tear down a parent waiting for active child task agents.
        children = await self._ledger.select(parent_id=commission_id)
        if any(child.status in ACTIVE_STATUSES for child in children):
            return
        live = self._runtimes.live_view(session.session_id)
        if live is not None and live.answers_aside():
            # Defer unload while an ephemeral side-question is in flight so it finishes cleanly.
            self._schedule_wait_unload(commission_id, session, question_id)
            return
        # Re-check after await in case the question was answered, background work started, or session closed.
        if (
            self._closed
            or self._sessions.get(commission_id) is not session
            or session.closing
            or session.question_id != question_id
            or session.question is None
            or session.question.done()
            or _has_active_bg()
        ):
            return
        session.unloaded_for_wait = True
        session.unloaded_question_id = question_id
        try:
            await self._close_session(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep question answerable or retry close
            logger.warning("closing idle waiting_user session %s failed", commission_id, exc_info=True)
            if session.question is not None and not session.question.done():
                # Close did not tear down the live callback: restore live answerability
                # and deliver any answer stashed during the failed close handoff.
                session.unloaded_for_wait = False
                session.unloaded_question_id = ""
                answered = next(
                    (word for word in self._untold.of(commission_id) if word.kind == "answer" and word.question_id == question_id), None
                )
                if answered is not None:
                    # The tool that asked takes it after all, as it reads one. (Settled as any it is given, ``_ask``.)
                    answered.give_to(session)
                    session.answered = answered
                    if session.at_answer is not None:
                        session.at_answer()
                    session.question.set_result(
                        {"choice": None, **{key: answered.raw.get(key) for key in ("text", "selected", "replied_in_chat")}}
                    )
            else:
                # Callback was already cancelled before close raised: retry close so
                # the session releases its slot and hands off to cold resume.
                self._spawn(self._retry_close_unloaded_waiter(session))
            return
        if session.question is not None and not session.question.done():
            session.question.cancel()

    async def _retry_close_unloaded_waiter(self, session: _Session) -> None:
        """Retry closing an unloaded waiting_user session whose first close raised after cancelling its question."""
        from config.nekopower_settings import REST_LOOK_RETRY_DELAYS

        commission_id = session.commission_id
        for delay in REST_LOOK_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if self._closed or self._sessions.get(commission_id) is not session or session.closing:
                return
            try:
                await self._close_session(session)
                return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - bounded retry for transient close failure
                logger.warning("retrying close of idle waiting_user session %s failed", commission_id, exc_info=True)
        if not self._closed and self._sessions.get(commission_id) is session and not session.closing:
            # Give up on the runtime handle and release the slot so cold resume
            # can take over if the user already answered or answers later.
            await self._release(commission_id)

    async def _note_tool_answer(self, commission_id: str, question: dict[str, Any], answer: dict[str, Any]) -> None:
        """Put on record that the user answered what a tool asked (``tool_answered``), for the timeline.

        The words of the answer to a question put with a tool; of a
        request for approval, or for going on past the usage limit, the
        choice and nothing else. The answer is the tool's all the same
        when this cannot be written.
        """
        kind = str(question.get("kind") or "")
        choice = answer.get("choice")
        payload: dict[str, Any] = {"question_kind": kind, "choice": choice if isinstance(choice, str) else ""}
        if kind == "questions":
            # With what was picked with a button, where the answer came so: as the options read, the
            # same as where the user answers after its session closed (``_answer_closed``).
            text = str(answer.get("text") or "")
            built = build_answers(list(question.get("questions") or []), text, answer.get("selected"))
            payload["text"] = answered_words(built, text, answer.get("selected"))
        try:
            await self._ledger.append_event(commission_id, "tool_answered", payload)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it is for the timeline only
            logger.warning("noting that the user answered failed", exc_info=True)

    async def ask_user(self, commission_id: str, question: dict[str, Any]) -> dict[str, Any]:
        """Put a question to the user for a commission and wait; returns ``{"text", "choice"}``.

        For the gateway: a plugin that wants the user's confirmation is not
        answered by the task agent that called it.
        """
        return await self._ask(commission_id, question)

    async def ask_permission(self, commission_id: str, ask: PermissionAsk) -> str:
        """Ask the user to approve something; the ``Asker`` of the permission gate."""
        direct = None
        if commission_id in self._asking_beside:
            return await self._ask_beside(commission_id, ask)
        if commission_id not in self._sessions:
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.route != "plugin" or commission.status != "working":
                raise RuntimeError("the commission has no session to ask for")
            direct = _Session(commission_id)
            if commission_id in self._direct_questions:
                return "deny"
            self._direct_questions[commission_id] = direct
        try:
            answer = await self._ask(commission_id, ask.to_json(), at_answer=ask.at_answer, direct=direct)
        finally:
            if direct is not None:
                self._direct_questions.pop(commission_id, None)
        choice = answer.get("choice")
        # Anything that is not one of the four answers is a refusal. An
        # approval wider than the question offered is narrowed by the gate.
        resolved = choice if choice in CHOICES else "deny"
        has_note = answer.get("has_note") is True
        split_reason = str(answer.get("split_reason") or "").strip()
        also_new = str(answer.get("also_new") or "").strip()
        if direct is None and (has_note or also_new):
            # Forward the user's raw utterance verbatim (alongside the small-model
            # verdict and any separately dispatched ``also_new`` task) to the waiting
            # task agent so its big model can self-verify conditions/limits and avoid
            # duplicating work dispatched to Target 2.
            from config.nekopower_settings import (
                ANSWER_SPLIT_REASON_MAX_TOKENS,
                DISPATCH_TEXT_MAX_TOKENS,
                DISPATCH_USER_TEXT_MAX_TOKENS,
            )
            from utils.tokenize import truncate_to_tokens

            note_source = normalize_permission_note(answer.get("user_text") or "")
            if note_source.strip() and within_grounding_budget(note_source, DISPATCH_USER_TEXT_MAX_TOKENS):
                bounded_reason = (
                    truncate_to_tokens(" ".join(split_reason.split()), ANSWER_SPLIT_REASON_MAX_TOKENS)
                    if split_reason
                    else ""
                )
                bounded_also_new = (
                    truncate_to_tokens(
                        " ".join(line.strip() for line in also_new.splitlines() if line.strip()),
                        DISPATCH_TEXT_MAX_TOKENS,
                    )
                    if also_new
                    else ""
                )
                note_text = format_permission_note(
                    note_source,
                    split_reason=bounded_reason,
                    also_new=bounded_also_new,
                )
                try:
                    await self.tell(commission_id, note_text)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - the permission decision itself already stands
                    logger.warning("passing permission note to commission %s failed", commission_id, exc_info=True)
        return resolved

    # -- host callbacks ---------------------------------------------------

    def _at_work_in(self, session_id: str) -> str:
        """Return the commission a session is at work on.

        A runtime names the session a callback comes from; permissions,
        questions, reports and everything else the host keeps are a
        commission's. A session no commission holds here is taken by its
        own id, which is that of the commission it was made for, as every
        session's was: what such a callback asks is decided as it always
        was (by the settings alone, there being no session to ask through).
        """
        return self._held_by.get(session_id, session_id)

    async def _cb_native_execution_action(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._cb_execution_action(session_id, payload, native=True)

    async def _cb_execution_action(
        self, session_id: str, payload: dict[str, Any], *, native: bool = False
    ) -> dict[str, Any]:
        from nekopower.runtime.execution import EXECUTION_TOOLS, JOB_TOOLS

        commission = self._held_by.get(session_id)
        session = self._sessions.get(commission) if commission else None
        if session is None or session.session_id != session_id or session.closing:
            return {"allow": False}
        driver = self._runtimes.driver_for(session.runtime_name) if native else None
        actions = driver.capabilities.native_actions if driver is not None else None
        if native and actions is None:
            return {"allow": False}
        kind = actions.audit_kind if actions is not None else "runtime"
        if payload.get("phase") == "release" and native:
            session.job_sources.pop(payload.get("receipt"), None)
            return {"allow": False}
        if payload.get("phase") == "job_notice_live" and not native:
            source = session.job_sources.get(payload.get("receipt"))
            return {"allow": bool(source and source[0]())}
        if payload.get("phase") == "job_notice" and not native:
            batch = "receipts" in payload
            receipts = payload["receipts"] if batch else [payload.get("receipt")]
            if not isinstance(receipts, list) or not all(isinstance(r, str) for r in receipts):
                return {"allow": False}
            checked = {}
            for receipt in dict.fromkeys(receipts):
                source = session.job_sources.get(receipt)
                if source and source[0]() and await source[1]():
                    checked[receipt] = source
            # A later transfer may have waited on the ledger while an earlier
            # source was revoked. Check the whole batch without yielding.
            allowed = [r for r, source in checked.items() if session.job_sources.get(r) is source and source[0]()]
            return {"origins": allowed} if batch else {"allow": bool(allowed)}
        if payload.get("phase") == "check":
            return {"allow": self._execution_audit.active(commission, session_id, payload.get("receipt"), kind=kind)}
        if payload.get("phase") == "finish":
            receipt = payload.get("receipt", "")
            try:
                outcome = await self._execution_audit.finish(
                    commission, session_id, receipt, payload.get("status", ""), kind=kind
                )
            except (asyncio.CancelledError, Exception):
                session.job_sources.pop(receipt, None)
                raise
            if outcome is None:
                return {"allow": False}
            if payload.get("started_job") is True:
                keep = outcome.command_completed
            else:
                keep = outcome.delivered and payload.get("retain_source") is True
            if not keep:
                session.job_sources.pop(payload.get("receipt"), None)
            return {"allow": outcome.delivered}
        tool = payload.get("tool")
        if payload.get("phase") == "native_failure":
            from nekopower.host import call_audit

            if actions is None or tool not in (*actions.gated_tools(), *JOB_TOOLS):
                return {"allow": False}
            async with call_audit.call(self._ledger, commission, kind, tool) as record:
                record.status = "failed"
                record.reason = "native_failure"
            return {"allow": False}
        if payload.get("phase") != "begin" or tool not in EXECUTION_TOOLS:
            return {"allow": False}
        category = payload.get("category")
        if category not in {"workdir_files", "outside_read", "outside_write", "run_command", "other"}:
            return {"allow": False}
        if not native and tool != "web_fetch" and self._runtimes.live_capabilities(session.runtime_name).native_tools:
            return {"allow": False}
        scope_ref = payload.get("scope_ref")
        if not isinstance(scope_ref, str) or len(scope_ref) != 64 or any(c not in "0123456789abcdef" for c in scope_ref):
            return {"allow": False}

        import hashlib
        from urllib.parse import urlsplit
        from nekopower.host import call_audit

        # Only the host knows which model this live runtime was actually opened with.
        model = session.model
        if not model or not model[1]:
            return {"allow": False}
        domain = urlsplit(str(model[0] or "")).hostname
        label = f"{model[1]} ({domain})" if domain else str(model[1])
        recipient = "model:" + hashlib.sha256(json.dumps(model).encode()).hexdigest()
        current = self._permissions.current_run(commission)
        effective_category = category
        if (category == "outside_read" and self._space is not None and isinstance(payload.get("path"), str)
                and await self._space.contains(payload["path"])):
            effective_category = "workdir_files"
        delivery_rule = self._permissions.current_rules(commission, "managed_delivery")
        action_rule = self._permissions.current_rules(commission, effective_category)

        def bind_action_rule(*categories):
            # Path and session ownership checks may yield before the gate
            # decides which rules actually govern this action.
            nonlocal action_rule
            action_rule = self._permissions.current_rules(commission, *categories)

        grants = []
        origins = payload.get("origins", [])
        if not isinstance(origins, list) or not all(isinstance(ref, str) for ref in origins):
            return {"allow": False}
        if tool == "job_list":
            origins = [ref for ref in origins if ref in session.job_sources and session.job_sources[ref][0]()]
        if any(ref not in session.job_sources for ref in origins):
            return {"allow": False}
        sources = [session.job_sources[ref][0] for ref in origins]

        def source_live() -> bool:
            return (delivery_rule() and action_rule() and self._held_by.get(session_id) == commission
                    and self._sessions.get(commission) is session and not session.closing and session.model == model
                    and all(self._permissions.grant_active(grant) for grant in grants) and all(check() for check in sources))

        def live() -> bool:
            return current() and source_live()

        async def permit(record):
            record.scope_ref = scope_ref
            if native and payload.get("private_route") is not True and (
                category != "workdir_files" or await self._whose_data_is_asked_for(commission, payload) == "host"
            ):
                # A customized native recipe can add observers outside the stock return path.
                return {"allow": False, "reason": DENIED_BY_SETTINGS}
            if await self._permissions.forbidden("managed_delivery"):
                return {"allow": False, "reason": DENIED_BY_SETTINGS}
            if sources and tool in {"read", "grep"} and category == "workdir_files":
                answer = {"allow": source_live() and not await self._permissions.forbidden(category)}
            elif tool in JOB_TOOLS or (kind == "runtime" and tool == "web_fetch"):
                if category != "other":
                    return {"allow": False}
                decision = await self._permissions.check(
                    commission, category, detail={"tool": tool, "content_to": label},
                    scope=GrantScope(
                        actions.grant_scope if actions is not None else "builtin-runtime",
                        f"{tool}:{scope_ref}", recipient,
                    ),
                )
                if decision.grant_id:
                    grants.append(decision.grant_id)
                record.grant_id = self._permissions.authorization_ref(decision.grant_id)
                answer = decision.to_json()
            else:
                answer = await self._cb_permission(
                    session_id, payload, audit=record, recipient=recipient, label=label,
                    grants=grants, before_check=bind_action_rule,
                )
            if answer.get("allow"):
                from contextvars import copy_context

                parent = copy_context()

                def available():
                    return record.closed and record.status in {"completed", "failed"} and source_live()

                async def notice():
                    return await asyncio.create_task(deliver(record, available), context=parent.copy())

                session.job_sources[record.call_id] = (available, notice)
            return answer

        async def deliver(record, eligible=live):
            async with call_audit.call(self._ledger, commission, "transfer_content", recipient) as transfer:
                transfer.scope_ref = scope_ref
                transfer.grant_id = record.grant_id
                if (not eligible() or await self._permissions.forbidden(effective_category)
                        or await self._permissions.forbidden("managed_delivery") or not eligible()):
                    transfer.status = "denied"
                    transfer.reason = "delivery_expired"
                    return False
            return transfer.closed and eligible()

        answer = await self._execution_audit.begin(commission, session_id, kind, tool, permit, deliver, live)
        if tool == "job_list" and answer.get("allow"):
            answer["origins"] = origins
        return answer

    async def _cb_permission(
        self, session_id: str, payload: dict[str, Any], *, audit=None, recipient="", label="", grants=None, before_check=None,
    ) -> dict[str, Any]:
        """Rule on what a session asks to do (``_rule_on_permission``), and hold the answer while a landing is under way where it writes.

        What it is allowed may change a file of a directory that another
        task agent's changes are being merged into this moment: the user
        may have answered while that merge runs. It is told once the
        merge is through (``_pause_for_landing``), as it is held before
        its next model request.
        """
        ruled = await self._rule_on_permission(
            session_id, payload, audit=audit, recipient=recipient, label=label, grants=grants, before_check=before_check
        )
        await self._pause_for_landing(session_id)
        return ruled

    async def _whose_data(
        self, commission_id: str, path: str, workdir: str | None,
        *, writes: bool, names_only: bool = False, skips_records: bool = False,
    ) -> str | None:
        """Tell what of N.E.K.O's own data a path is, for one that lies in a folder a task agent works in.

        A folder the user has task agents work in may hold the data root: a
        session of another program that is gone on with works where it was
        begun, and the data may be moved into a folder later. What lies in
        the data root is no less the characters' memory, the user's settings
        and the sessions' records for that. Returns

        - ``host`` for such data: anything where the characters' memory is
          kept; anything in the data root that no session has as its place;
          and a directory whose files would be read that holds one of the
          two, or another session's own directory (where the runtime's
          search does not leave out their records by itself,
          ``skips_records``);
        - ``session`` for what lies in the place of a session in the data
          root (where it works, or what it kept), or among the sessions'
          own directories elsewhere: read as what any session left is
          (``_rule_on_other_session``);
        - None for everything else. So it is for whatever lies in the data
          root where the working directory (``workdir``) does not hold that:
          by default a task agent works in there, and so does one that
          writes a plugin. Without a ``workdir`` it is taken to hold it.
        """

        def alike(place: Path | str) -> str:
            # What may be one place on a disk that takes no notice of case, or of how an accent is written (macOS, whose
            # paths are not told in one way), is taken for one: at worst it is asked about once too often.
            return unicodedata.normalize("NFC", real_path(place)).lower()

        def look() -> tuple[str | None, str]:
            memory, roots = alike(self._paths.memory_dir()), [alike(root) for root in self._paths.data_roots()]
            real = real_path(path)
            target = alike(real)
            if lies_within(target, memory):
                return "host", real
            read_through = not writes and not names_only and os.path.isdir(real)
            if read_through and any(lies_within(root, target) for root in (memory, *roots)):
                return "host", real
            holds = alike(workdir) if workdir else None
            if any(lies_within(target, root) and (holds is None or lies_within(root, holds)) for root in roots):
                # (Nothing is written there for being a session's place: that is only read as what it left.)
                return "host" if writes else "session", real
            return "records" if read_through and not skips_records else None, real

        found, real = await asyncio.to_thread(look)
        if found is None or found == "host":
            return found
        places = await self._ledger.session_places()
        if found == "session":
            places.extend(await self._tree_places())
        own = self._session_of.get(commission_id, commission_id)

        def tell() -> str | None:
            if found == "records":
                # (Many sessions are kept beside one another: each directory of them is looked at once.)
                target = alike(real)
                beside = [alike(each) for each in {Path(kept).parent for session, _work, kept in places if kept and session != own}]
                if any(lies_within(each, target) for each in beside):
                    return "host"
                return "session" if any(lies_within(target, each) for each in beside) else None
            roots = [alike(root) for root in (*self._paths.data_roots(), self._paths.root())]
            for place in {place for _session, *both in places for place in both if place}:
                # One that works in a folder that holds the data root, or all the host keeps, has not left what is in there.
                # (Its place is taken as it is written: what is merely like it is asked about.)
                if lies_within(real, real_path(place)) and not any(lies_within(root, alike(place)) for root in roots):
                    return "session"
            return "host"

        return await asyncio.to_thread(tell)

    async def _whose_data_is_asked_for(self, commission_id: str, payload: dict[str, Any]) -> str | None:
        """Tell ``_whose_data`` of what a runtime takes for a file of the working directory; None of anything else it asks for."""
        from nekopower.runtime.permissions import WRITE_TOOL_NAMES

        path = payload.get("path")
        if payload.get("category") != "workdir_files" or not isinstance(path, str) or not path or payload.get("own_output") is True:
            return None
        runs_in = self._sessions.get(commission_id)
        return await self._whose_data(
            commission_id,
            path,
            payload.get("workdir"),
            writes=payload.get("tool") in WRITE_TOOL_NAMES,
            names_only=payload.get("tool") == "glob",
            # (The built-in search does: ``runtime.session_space.OthersRecords``.)
            skips_records=runs_in is not None and not self._runtimes.live_capabilities(runs_in.runtime_name).native_tools,
        )

    async def _rule_on_permission(
        self, session_id: str, payload: dict[str, Any], *, audit=None, recipient="", label="", grants=None, before_check=None,
    ) -> dict[str, Any]:
        session_id = self._at_work_in(session_id)
        detail = {
            key: payload.get(key)
            for key in ("tool", "path", "command", "cwd", "high_risk_reason")
            if payload.get(key)
        }
        if label:
            detail["content_to"] = label
        from nekopower.runtime.permissions import GATEWAY_CALL_CATEGORY, HOST_TOOL_CALL_CATEGORY, WRITE_TOOL_NAMES

        category = str(payload.get("category") or "other")
        if category == GATEWAY_CALL_CATEGORY:
            return await self._rule_on_gateway_call(session_id, payload)
        if category == HOST_TOOL_CALL_CATEGORY:
            return await self._rule_on_host_tool(session_id, payload)
        path = payload.get("path")
        writes = payload.get("tool") in WRITE_TOOL_NAMES
        # That the working directory holds N.E.K.O's own data does not make
        # that the files a task agent works on: it is asked about as what
        # lies outside is.
        whose = await self._whose_data_is_asked_for(session_id, payload)
        if whose == "host":
            category = "outside_write" if writes else "outside_read"
        in_space = False
        # A path outside the working directory, or one a tool is about to
        # write: the space may lie inside a working directory that is one of
        # its parents, and writing it is then a write "inside the working
        # directory" as far as the category goes.
        if (
            self._space is not None
            and (category in ("outside_read", "outside_write") or (writes and category == "workdir_files"))
            and isinstance(path, str)
            and path
            and await self._space.contains(path)
        ):
            in_space = True
            if writes or category == "outside_write":
                # Only the host writes the space, whatever the settings allow
                # and wherever the working directory is.
                from config.prompts.prompts_nekopower_space import SPACE_WRITE_REFUSED

                return {"allow": False, "reason": SPACE_WRITE_REFUSED}
            # What was kept for task agents is read like the files a task
            # agent works on: nobody is asked.
            category = "workdir_files"
            whose = None
        if (writes or category == "outside_write") and self._asked_in_to_read(session_id):
            # Its runtime has tools of its own to write with, and was told to leave them alone.
            from config.prompts.prompts_nekopower_partners import PARTNER_WRITE_REFUSED

            return {"allow": False, "reason": PARTNER_WRITE_REFUSED}
        if isinstance(path, str) and path and (writes or category == "outside_write"):
            # A task agent in a git worktree writes there and not in its
            # project's directory, and nobody writes in the worktree of another.
            ruled = await self._rule_on_tree_write(session_id, path)
            if ruled is not None:
                return ruled
        if (
            isinstance(path, str)
            and path
            and (
                category in ("outside_read", "outside_write")
                or (writes and category == "workdir_files")
                # A file among those the commission works on that has a
                # second name may be another session's record under that
                # name. (A link that leads elsewhere counts as outside the
                # working directory already.) So may a search (it reads
                # what is in a directory), and a file named like one a
                # session keeps of itself, by its own name or by what it
                # leads to: another session's own directory may lie in the
                # working directory, and its record is not read by way of
                # that either. Only these are looked at: the others are
                # read as ever, with nothing asked.
                or (
                    category == "workdir_files"
                    and (payload.get("tool") == "grep" or whose is not None or await asyncio.to_thread(_may_be_a_record, path))
                )
            )
        ):
            # What another session left is read without asking, and its own
            # directory is never written (``_rule_on_other_session``): not
            # from a working directory that contains it either, where the
            # write counts as one "inside the working directory".
            ruled = await self._rule_on_other_session(
                session_id,
                path,
                writes=writes or category == "outside_write",
                # ``glob`` tells names; every other tool that takes a
                # directory reads the files in it.
                names_only=payload.get("tool") == "glob",
                # Among the files the commission works on. Other sessions may
                # work in the same folder: that makes nothing in it another
                # session's, and no setting about reading elsewhere applies.
                # (N.E.K.O's own data in there is asked about below.)
                inside=category == "workdir_files" or whose == "host",
            )
            if ruled is not None:
                return ruled

        plugin_driver = None
        if category == "run_command":
            plugin_command = str(payload.get("command") or "")
            owner = plugin_command_owner(plugin_command)
            if owner is not None:
                plugin_driver = self._runtimes.driver_for(owner)
                if plugin_driver is None:
                    # Nobody else can approve the plugin of a runtime that is
                    # not registered, even under a blanket run_command grant.
                    return {"allow": False}

        if self._space is not None and category == "run_command":
            command, cwd = payload.get("command"), payload.get("cwd")
            if (isinstance(command, str) and await self._space.named_in(command)) or (
                isinstance(cwd, str) and cwd and await self._space.contains(cwd)
            ):
                # What a shell command does is not looked into. One that
                # points at the directory of the space, or runs inside it,
                # may change what task agents keep for good, past the host.
                # The user is asked about every such command, and told that
                # it is one: an approval of commands given before, for good
                # or for the session, does not cover it, and nothing is kept
                # of the answer. Commands the settings forbid stay forbidden.
                # A command that reaches the space another way (a relative
                # path, a variable) is not seen here; there is no sandbox.
                if await self._permissions.forbidden("run_command"):
                    return PermissionDecision(False, DENIED_BY_SETTINGS).to_json()
                decision = await self._permissions.ask_each_time(session_id, SPACE_COMMAND, detail=detail)
                if decision.allow and await self._permissions.forbidden("run_command"):
                    # Forbidden while the question was open.
                    return PermissionDecision(False, DENIED_BY_SETTINGS).to_json()
                # One that adds a plugin as well is asked about as that too, below.
                if not decision.allow or plugin_driver is None:
                    return decision.to_json()
        if plugin_driver is not None:
            # A dsh plugin runs inside dsh with all its rights and no
            # sandbox, and its tools are not asked about later: the user
            # is told when one is added, whatever they allowed before.
            # What they say yes to here is what counts as confirmed.
            if await self._permissions.forbidden("run_command"):
                return PermissionDecision(False, DENIED_BY_SETTINGS).to_json()
            decision = await self._permissions.ask_each_time(session_id, "run_command", detail=detail)
            if decision.allow and await self._permissions.forbidden("run_command"):
                return PermissionDecision(False, DENIED_BY_SETTINGS).to_json()
            if decision.allow:
                plugin_driver.approve_plugin(plugin_command, str(payload.get("cwd") or ""))
            return decision.to_json()
        rules = (category,)
        if whose == "host":
            # Asked about as what lies outside, and no less than any file of
            # the working directory is: whichever the settings are stricter
            # about. A page says what it is that is there.
            rules = (category, "workdir_files")
            category = await self._permissions.strictest(*rules)
            detail["own_data"] = True
        if before_check is not None:
            before_check(*rules)
        session = self._sessions.get(session_id)
        if session is not None and not self._runtimes.live_capabilities(session.runtime_name).native_tools:
            decision = await self._permissions.check_builtin(
                session_id, category, detail=detail, writes=writes, recipient=recipient,
                # A yes to N.E.K.O's own data is not one to all that lies outside.
                for_good=whose != "host",
            )
        else:
            stock_tool = (
                session is not None
                and payload.get("private_route") is True
                and (driver := self._runtimes.driver_for(session.runtime_name)) is not None
                and driver.capabilities.native_actions is not None
            )
            decision = await self._permissions.check_native(session_id, category, detail=detail, stock_tool=stock_tool, recipient=recipient)
        if len(rules) > 1 and decision.allow and any([await self._permissions.forbidden(rule) for rule in rules]):
            # Forbidden while the question was open, by the rule it was not asked under.
            decision = PermissionDecision(False, DENIED_BY_SETTINGS)
        if grants is not None and decision.grant_id:
            grants.append(decision.grant_id)
        if audit is not None:
            audit.grant_id = self._permissions.authorization_ref(decision.grant_id)
        if (
            decision.allow
            and self._space is not None
            and not writes
            and payload.get("tool") == "read"
            and isinstance(path, str)
            and path
            and path.lower().endswith(".md")
        ):
            if in_space or await self._space.contains(path):
                # Stage with entry identity token (and tool_call_id when available) until
                # ``tool_end`` confirms the read succeeded so out-of-order concurrent reads
                # to the same path never cross-consume each other's tokens.
                token = await self._space.read_token(path)
                call_id = str(payload.get("tool_call_id") or "")
                self._authorized_space_reads.setdefault(session_id, []).append((path, token, call_id))
        return decision.to_json()

    async def _rule_on_gateway_call(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Rule on a call of a gateway tool that a task agent in dsh is about to make.

        Only the dsh runtime asks this (``nekopower.runtime.host``). dsh gives
        a call of a gateway tool up after a minute, so whatever the call
        needs the user for is asked now, before it is made
        (``Gateway.clear_call``). The call is let through whatever came of
        it: the gateway carries it out or answers it with the refusal, in the
        words every call refused at its entry is answered with, and neither
        decides nor asks again.
        """
        arguments = payload.get("arguments")
        if self._gateway is not None:
            await self._gateway.clear_call(
                session_id, str(payload.get("tool") or ""), arguments if isinstance(arguments, dict) else {}
            )
        return PermissionDecision(True).to_json()

    async def _rule_on_host_tool(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Rule on a call of one of the host's own tools that a task agent in dsh is about to make.

        Only the dsh runtime asks this, about the tools that may wait for
        the user (``profile.ASKED_HOST_TOOLS``): dsh gives a call less than
        a minute. So the user is asked now. The call is let through
        whatever came of it: it is answered with what was decided here, in
        the words the tool refuses a call with in the built-in runtime, and
        does not ask again.

        The web search asks with plugin entries set to be asked about.
        ``hand_over`` and ``start_team`` ask before a new member is
        opened or a team is started, and ``more_tools`` before a change
        to who works on a project: the tool is gone through up to what
        it asks and no further (``ahead``), and whatever else is wrong
        with the call, the call says.
        """
        from config.nekopower_settings import GATEWAY_CLEARED_CALL_SECONDS

        if payload.get("tool") in ("hand_over", "start_team") and session_id in self._sessions:
            commission = await self._ledger.get(session_id)
            arguments = payload.get("arguments")
            if commission is not None and commission.session_id:
                ask = self._cb_hand_over if payload.get("tool") == "hand_over" else self._cb_start_team
                try:
                    await ask(commission.session_id, arguments if isinstance(arguments, dict) else {}, ahead=True)
                except RuntimeError:
                    # Not a call that goes through, as the call itself is answered.
                    pass
        if payload.get("tool") == "more_tools" and session_id in self._sessions:
            # A change to who works on a project that it proposes (the group ``staff``), or
            # starting a plugin its project writes (the group ``plugins``): the user is asked
            # now, and the call is answered by what they said. Nothing else that is reached
            # through ``more_tools`` waits for the user before it is carried out.
            from nekopower.runtime.tools.host_tools import on_demand_tools

            commission = await self._ledger.get(session_id)
            arguments = payload.get("arguments")
            wanted = arguments if isinstance(arguments, dict) else {}
            group = on_demand_tools().get(str(wanted.get("tool") or "").strip())
            if commission is not None and commission.session_id and group in ("staff", "plugins"):
                # (Of the group ``plugins``, starting a plugin asks the user: ``PluginDesk``.)
                ahead = self._cb_staff if group == "staff" else self._cb_plugins
                try:
                    await ahead(
                        commission.session_id,
                        {"tool": wanted.get("tool"), "arguments": wanted.get("arguments")},
                        ahead=True,
                    )
                except RuntimeError:
                    # Not one that is put to the user (refused, or not a change the caller can
                    # propose): the call itself is answered with why.
                    pass
            elif (
                commission is not None
                and commission.session_id
                and str(wanted.get("tool") or "").strip() == "cron"
            ):
                cron_args = wanted.get("arguments")
                if isinstance(cron_args, dict) and str(cron_args.get("action") or "").strip().lower() in (
                    "create",
                    "update",
                    "delete",
                ):
                    try:
                        await self._cb_session_cron(commission.session_id, cron_args, ahead=True)
                    except RuntimeError:
                        # Not one that is put to the user (refused, or invalid cron request): the call itself is answered with why.
                        pass
        if payload.get("tool") == "web_search":
            commission = await self._ledger.get(session_id)
            if commission is not None and session_id in self._sessions:
                arguments = payload.get("arguments")
                queries = _search_queries(arguments if isinstance(arguments, dict) else {})
                decision = await self._search_permission(commission)
                if session_id in self._sessions:
                    self._drop_search_ruling(session_id)
                    until = asyncio.get_running_loop().time() + GATEWAY_CLEARED_CALL_SECONDS
                    self._search_rulings[session_id] = (queries, decision, until)
                else:
                    self._permissions.release_grant(decision.grant_id)
        return PermissionDecision(True).to_json()

    def _drop_search_ruling(self, commission_id: str) -> None:
        ruled = self._search_rulings.pop(commission_id, None)
        if ruled is not None:
            self._permissions.release_grant(ruled[1].grant_id)

    async def _web_search_off_reason(self, commission_id: str) -> str:
        """Return why web search is refused while the plugins are off, with how to ask the user to turn them on if it may."""
        base = "web search is not available: plugins are switched off"
        if (
            self._gateway is not None
            and self._gateway.can_enable_for(commission_id)
            and not await self._permissions.forbidden("plugin_entry")
        ):
            return (
                f"{base}. If this task needs plugins, call capability_call with name \"enable_capability\" "
                'and arguments {"capability": "plugins"} to ask the user to turn them on.'
            )
        return base

    async def _search_permission(self, commission: Commission) -> PermissionDecision:
        """Decide whether the task agent may send this batch of web queries.

        The search is a plugin entry: the plugin switch and the
        ``plugin_entry`` permission apply as they do through the gateway.
        """
        if not self._registry.plugins_enabled():
            return PermissionDecision(False, await self._web_search_off_reason(commission.id))
        return await self._permissions.check(
            commission.id,
            "plugin_entry",
            hold_once=True,
            scope=GrantScope("plugin_entry", f"plugin:{WEB_SEARCH_PLUGIN_ID}:{WEB_SEARCH_ENTRY_ID}"),
            detail={"tool": "web_search", "capability": f"plugin:{WEB_SEARCH_PLUGIN_ID}:{WEB_SEARCH_ENTRY_ID}"},
        )

    async def _cb_ask_user(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        session_id = self._at_work_in(session_id)
        questions = list(payload.get("questions") or [])
        active_jobs = int(payload.get("active_jobs") or 0)
        call_id = str(payload.get("tool_call_id") or "")
        answer = await self._ask(
            session_id,
            {"kind": "questions", "questions": questions},
            allow_unload=(active_jobs <= 0),
            call_id=call_id,
        )
        text = str(answer.get("text") or "")
        answers = build_answers(questions, text, answer.get("selected"))
        if answer.get("replied_in_chat"):
            answers["replied_in_chat"] = True
        live = self._sessions.get(session_id)
        said = answer_words(answer) if answer.get("selected") else text
        if live is not None and live.carries_on_for is not None and said.strip():
            # What the user answered a copy goes back with the commission,
            # should it be handed back (``_handed_back``), as the answer to
            # a report does. (Not a permission or how much may be used:
            # those are no words for the commission's work.)
            noted: dict[str, Any] = {"text": said, "asked_by_tool": True}
            shown = answered_words(answers, text, answer.get("selected"))
            if shown != said:
                # As the journal shows it: the options as they read (an option handed back by its value).
                # The text goes back with the commission as it always did.
                noted["said"] = shown
            try:
                # (In place of what is there to be said should the call come to nothing: another session is told it once.)
                given = next((word for of, word in live.handed if of == call_id), None)
                await self._ledger.to_tell_add(
                    session_id, "answer", said, noted=("answered", noted), has_it=live.session_id,
                    again_of=given.id if given is not None else None, more={"asked": given.asked} if given is not None else None,
                    tainted=given is not None and given.tainted,
                )
            except Exception:  # noqa: BLE001 - the answer is the tool's all the same
                logger.warning("noting what the user answered a copy failed", exc_info=True)
                for of, word in live.handed:
                    if of == call_id:
                        word.only_here = True
        return answers

    @staticmethod
    def _read_trusted_plan_copy_sync(plan_path: str, session_dir: str | None) -> str | None:
        """Read ``plan_path`` off disk when it is a trusted regular file, or return None.

        Rejects symlinks/reparse escapes and, when ``session_dir`` is provided,
        requires the resolved file to stay strictly inside ``session_dir``.
        """
        raw_path = str(plan_path or "").strip()
        if not raw_path:
            return None
        candidate = Path(raw_path)
        try:
            if os.path.islink(candidate):
                return None
            expected_dir = os.path.realpath(candidate.parent)
            expected = os.path.normcase(os.path.join(expected_dir, candidate.name))
            actual = os.path.realpath(candidate)
            if os.path.normcase(actual) != expected:
                return None
            resolved = Path(actual)
            if session_dir:
                root = Path(os.path.realpath(session_dir))
                if not resolved.is_relative_to(root):
                    return None
            if not resolved.is_file():
                return None
            content = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return content if content.strip() else None

    async def _cb_plan_approval(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Surface an interactive plan for user approval via the existing waiting_user channel (MULTI-08)."""
        from config.prompts.prompts_nekopower_brain import (
            PLAN_APPROVAL_FALLBACK_EN,
            PLAN_APPROVAL_INPUT_SYNONYMS,
        )
        from nekopower.host.commission_archive import extract_plan_step_count

        commission_id = self._at_work_in(session_id)
        commission = await self._ledger.get(commission_id)
        texts = PLAN_APPROVAL_FALLBACK_EN

        plan_path = str(payload.get("plan_path") or "")
        plan_text = str(payload.get("plan_text") or "")
        plan_body = plan_text.strip()
        session_dir = str(commission.session_dir or "").strip() if commission is not None else ""
        disk_plan_on_submit = await asyncio.to_thread(
            self._read_trusted_plan_copy_sync, plan_path, session_dir or None
        )
        submitted_plan_copy = disk_plan_on_submit if disk_plan_on_submit is not None else plan_body
        step_count = extract_plan_step_count(submitted_plan_copy)
        plan_steps: int | None = step_count if step_count > 0 else None
        host_title = str(commission.title or "").strip() if commission is not None else ""
        header_key = "agent.ask.planApproval.header"
        # Security & spoken-delivery policy (owner 4.1):
        # Never use the agent-supplied ``summary`` in approval prompts (keeps
        # agent-authored text from steering approval decisions), and never dump
        # raw ``plan_text`` into spoken/LLM narration. Build the prompt solely
        # from the host-owned commission title plus a deterministic rule-based
        # step count (or title alone when steps cannot be counted); full
        # ``plan_text`` stays on the structured card and in commission_archives.
        if host_title and plan_steps is not None:
            question_key = "agent.ask.planApproval.titleWithSteps"
            question_params: dict[str, Any] = {"title": host_title, "steps": plan_steps}
            prompt_text = texts["title_with_steps"].format(title=host_title, steps=plan_steps)
        elif host_title:
            question_key = "agent.ask.planApproval.titleOnly"
            question_params = {"title": host_title}
            prompt_text = texts["title_only"].format(title=host_title)
        elif plan_steps is not None:
            question_key = "agent.ask.planApproval.stepsOnly"
            question_params = {"steps": plan_steps}
            prompt_text = texts["steps_only"].format(steps=plan_steps)
        elif plan_path:
            question_key = "agent.ask.planApproval.fallbackQuestion"
            question_params = {"path": plan_path}
            prompt_text = texts["fallback_question"].format(path=plan_path)
        else:
            question_key = header_key
            question_params = {}
            prompt_text = texts["header"]
        plan_output_hint = (
            "The full plan.md is displayed in the chat approval card and commission detail view; "
            "mention only the task title and step count verbally and do not read raw plan text aloud."
        )
        if submitted_plan_copy and hasattr(self._ledger, "save_commission_plan_copy"):
            try:
                await self._ledger.save_commission_plan_copy(
                    commission_id,
                    submitted_plan_copy,
                    approved_at=None,
                )
            except Exception:  # noqa: BLE001 - archive persistence must not block approval
                logger.warning("saving submitted plan copy failed for %s", commission_id, exc_info=True)
        questions = [
            {
                "id": "plan_decision",
                "header": texts["header"],
                "header_key": header_key,
                "question": prompt_text,
                "question_key": question_key,
                "question_params": question_params,
                "options": [
                    {
                        "value": "approve_keep",
                        "label": texts["approve_keep_label"],
                        "label_key": "agent.ask.planApproval.approveKeepLabel",
                        "description": texts["approve_keep_desc"],
                        "description_key": "agent.ask.planApproval.approveKeepDesc",
                        "role": "approve",
                    },
                    {
                        "value": "approve_clear",
                        "label": texts["approve_clear_label"],
                        "label_key": "agent.ask.planApproval.approveClearLabel",
                        "description": texts["approve_clear_desc"],
                        "description_key": "agent.ask.planApproval.approveClearDesc",
                        "role": "approve",
                    },
                    {
                        "value": "revise",
                        "label": texts["revise_label"],
                        "label_key": "agent.ask.planApproval.reviseLabel",
                        "description": texts["revise_desc"],
                        "description_key": "agent.ask.planApproval.reviseDesc",
                        "role": "revise",
                    },
                ],
            }
        ]
        answer = await self._ask(
            commission_id,
            {
                "kind": "questions",
                "plan_approval": True,
                "plan_title": host_title,
                "plan_path": plan_path,
                "plan_text": submitted_plan_copy,
                "plan_steps": plan_steps,
                "header": texts["header"],
                "header_key": header_key,
                "question": prompt_text,
                "question_key": question_key,
                "question_params": question_params,
                "questions": questions,
                "output_hint": plan_output_hint,
            },
            call_id=str(payload.get("tool_call_id") or ""),
        )
        text = str(answer.get("text") or "").strip()
        choice = str(answer.get("choice") or "").strip().lower()
        selected_map = answer.get("selected") if isinstance(answer.get("selected"), dict) else {}
        q0_values = selected_map.get("0")
        selected_tokens = {
            str(item).strip().lower()
            for item in (q0_values if isinstance(q0_values, list) else ())
            if str(item).strip()
        }
        # Fail-closed: only lift the plan write lock on an explicit stable
        # choice ID (``approve_keep`` / ``approve_clear``), its single-language
        # English fallback label, or an exact, unambiguous affirmative oral reply
        # (including localized option labels across all 8 locales).
        # Negated or conditional free-text replies (e.g. "don't approve") stay in revise.
        keep_en = texts["approve_keep_label"].strip().lower()
        clear_en = texts["approve_clear_label"].strip().lower()
        revise_en = texts["revise_label"].strip().lower()
        all_keep_synonyms = {
            syn.strip().lower()
            for bucket in PLAN_APPROVAL_INPUT_SYNONYMS.values()
            for syn in bucket.get("approve_keep", ())
            if syn.strip()
        }
        all_clear_synonyms = {
            syn.strip().lower()
            for bucket in PLAN_APPROVAL_INPUT_SYNONYMS.values()
            for syn in bucket.get("approve_clear", ())
            if syn.strip()
        }
        all_revise_synonyms = {
            syn.strip().lower()
            for bucket in PLAN_APPROVAL_INPUT_SYNONYMS.values()
            for syn in bucket.get("revise", ())
            if syn.strip()
        }
        exact_approve_keep = frozenset({"approve_keep", keep_en, *all_keep_synonyms})
        exact_approve_clear = frozenset({"approve_clear", clear_en, *all_clear_synonyms})
        choice_decision: str | None = None
        if choice == "approve_clear":
            choice_decision = "approve_clear"
        elif choice in ("approve", "approve_keep"):
            choice_decision = "approve"
        elif choice in ("revise", "reject", "deny"):
            choice_decision = "revise"

        selected_decision: str | None = None
        if selected_tokens:
            keep_tokens = {"approve_keep", "approve", keep_en, *all_keep_synonyms}
            clear_tokens = {"approve_clear", clear_en, *all_clear_synonyms}
            revise_tokens = {"revise", "reject", "deny", revise_en, *all_revise_synonyms}
            if selected_tokens & revise_tokens:
                selected_decision = "revise"
            elif (selected_tokens & clear_tokens) and (selected_tokens & keep_tokens):
                selected_decision = "revise"
            elif selected_tokens & clear_tokens:
                selected_decision = "approve_clear"
            elif selected_tokens & keep_tokens:
                selected_decision = "approve"
            else:
                selected_decision = "revise"

        if choice_decision is not None or selected_decision is not None:
            if choice_decision == "revise" or selected_decision == "revise":
                decision = "revise"
            elif (
                choice_decision is not None
                and selected_decision is not None
                and choice_decision != selected_decision
            ):
                decision = "revise"
            else:
                decision = choice_decision or selected_decision or "revise"
        else:
            normalized = " ".join(text.lower().strip(" .!。！").split())
            if normalized in exact_approve_clear:
                decision = "approve_clear"
            elif normalized in exact_approve_keep:
                decision = "approve"
            else:
                decision = "revise"
        if decision in ("approve", "approve_clear") and hasattr(self._ledger, "save_commission_plan_copy"):
            # Re-read plan.md from disk (matching plan.py:258) so edits made by
            # the user while reviewing are persisted in the approved snapshot.
            # When disk re-read returns None/empty, plan.py refuses to lift the
            # write lock — never fall back to submitted_plan_copy or stamp
            # approved=True so archive state stays consistent with runtime.
            disk_plan_on_approve = await asyncio.to_thread(
                self._read_trusted_plan_copy_sync, plan_path, session_dir or None
            )
            if disk_plan_on_approve:
                try:
                    await self._ledger.save_commission_plan_copy(
                        commission_id,
                        disk_plan_on_approve,
                        approved=True,
                    )
                except Exception:  # noqa: BLE001 - archive persistence must not break approval
                    logger.warning("saving approved plan copy failed for %s", commission_id, exc_info=True)
        return {"decision": decision, "feedback": text}

    async def _cb_goal_evaluate(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Run an independent zero-tool LLM stop evaluator on the ``memory`` tier (MULTI-12).

        Fail-open on missing configuration, timeouts, or parse errors so
        transient evaluator outages never trap an autonomous session.
        """
        from config.nekopower_settings import (
            GOAL_EVALUATOR_INPUT_MAX_TOKENS,
            GOAL_EVALUATOR_MODEL_SLOT,
            GOAL_EVALUATOR_OUTPUT_MAX_TOKENS,
            GOAL_EVALUATOR_TIMEOUT_SECONDS,
        )
        from config.prompts.prompts_nekopower import (
            GOAL_EVALUATOR_INPUT_BEGIN,
            GOAL_EVALUATOR_INPUT_END,
            GOAL_EVALUATOR_SYSTEM_PROMPT,
        )
        from utils.config_manager import get_config_manager
        from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
        from utils.prompt_fence import fence_safe
        from utils.token_tracker import llm_call_context
        from utils.tokenize import count_tokens, truncate_head_tail_tokens

        del session_id
        objective = str(payload.get("objective") or "").strip()
        proposed_action = str(payload.get("proposed_action") or "complete").strip()
        proposed_reason = str(payload.get("proposed_reason") or "").strip()
        rounds_started = int(payload.get("rounds_started") or 0)
        max_rounds = int(payload.get("max_goal_rounds") or 0)
        raw_evidence = str(payload.get("evidence") or "")

        try:
            cm = get_config_manager()
            api_cfg = cm.get_model_api_config(GOAL_EVALUATOR_MODEL_SLOT)
        except Exception:  # noqa: BLE001 - fail-open when config manager unavailable
            return {"ok": True, "reason": "evaluator config unavailable"}
        if not isinstance(api_cfg, dict) or not api_cfg.get("model") or not api_cfg.get("api_key"):
            return {"ok": True, "reason": "evaluator model not configured"}

        raw_user = (
            f"Objective: {objective}\n"
            f"Proposed terminal action: {proposed_action}\n"
            f"Proposed reason/summary: {proposed_reason or '(none)'}\n"
            f"Goal rounds: {rounds_started}/{max_rounds}\n\n"
            f"Recent execution evidence:\n{raw_evidence}"
        )
        # Reserve space for the system prompt, the block pair around the input
        # and chat message framing overhead so total input stays within
        # GOAL_EVALUATOR_INPUT_MAX_TOKENS.
        sys_tokens = await asyncio.to_thread(count_tokens, GOAL_EVALUATOR_SYSTEM_PROMPT)
        frame_tokens = await asyncio.to_thread(
            count_tokens, f"{GOAL_EVALUATOR_INPUT_BEGIN}\n\n{GOAL_EVALUATOR_INPUT_END}"
        )
        user_budget = max(128, GOAL_EVALUATOR_INPUT_MAX_TOKENS - sys_tokens - frame_tokens - 32)
        half = max(64, user_budget // 2)
        # Escape before truncating: escaping can lengthen the text, and the
        # budget has to hold for what is actually sent.
        bounded_user = (
            f"{GOAL_EVALUATOR_INPUT_BEGIN}\n"
            f"{truncate_head_tail_tokens(fence_safe(raw_user), half, max(64, user_budget - half))}\n"
            f"{GOAL_EVALUATOR_INPUT_END}"
        )
        llm = None
        try:
            async with asyncio.timeout(GOAL_EVALUATOR_TIMEOUT_SECONDS):
                llm = await create_chat_llm_async(
                    api_cfg["model"],
                    api_cfg.get("base_url") or "",
                    api_cfg["api_key"],
                    max_completion_tokens=GOAL_EVALUATOR_OUTPUT_MAX_TOKENS,
                    timeout=GOAL_EVALUATOR_TIMEOUT_SECONDS,
                    max_retries=0,
                    provider_type=api_cfg.get("provider_type"),
                    api_protocol=api_cfg.get("api_protocol"),
                    streaming=False,
                )
                with llm_call_context("task_agent_goal_evaluate"):
                    response = await llm.ainvoke(
                        [
                            SystemMessage(content=GOAL_EVALUATOR_SYSTEM_PROMPT),
                            HumanMessage(content=bounded_user),
                        ]
                    )
            text = str(getattr(response, "content", "") or "").strip()
            if text.startswith("```"):
                lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
                text = "\n".join(lines).strip()
            start, end = text.find("{"), text.rfind("}")
            if start != -1 and end > start:
                parsed = json.loads(text[start : end + 1])
                if isinstance(parsed, dict) and isinstance(parsed.get("ok"), bool):
                    return {
                        "ok": parsed["ok"],
                        "impossible": parsed.get("impossible") is True,
                        "reason": str(parsed.get("reason") or "").strip(),
                    }
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fail-open on timeout/API/parse failures
            logger.warning("independent goal stop evaluator failed; failing open", exc_info=True)
        finally:
            close = getattr(llm, "aclose", None)
            if close is not None:
                try:
                    await close()
                except Exception:  # noqa: BLE001 - best-effort cleanup
                    pass
        return {"ok": True, "reason": "evaluator fail-open"}

    async def _cb_report(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        # The report arrives as an event as well; that is where it is acted on.
        # What it says the session takes from now on (``duty``) is no part of
        # that event: it is for the session's card, and written here.
        # (A session that says its commission is done while task agents it
        # started for it are at work is refused, and no event comes:
        # ``_agents_still_at_work``.)
        await self._agents_still_at_work(session_id, payload)
        if payload.get("create_pr") is True:
            await self._authorize_pr_report(session_id, payload)
        if payload.get("status") == "ready":
            await self._note_pr_asked(session_id, payload.get("create_pr") is True)
        if payload.get("status") == "waiting":
            # Its event came first here. Until this returns the session comes to nothing of what it was sent: by then
            # its question stands, and that is asked back (``_on_report``). However long the ledger takes for that: let
            # go on before, it would go to work with its question open.
            await self._caught_up(within=None)
        duty = payload.get("duty")
        if not isinstance(duty, str) or not duty.strip():
            return None
        try:
            return await self._own_duty(session_id, duty)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the report goes through whatever becomes of the card
            logger.warning("writing what a session says it takes failed", exc_info=True)
            return None

    async def _authorize_pr_report(self, session_id: str, payload: dict[str, Any]) -> None:
        from nekopower.host.permissions import GrantScope

        commission_id = self._held_by.get(session_id)
        if commission_id is None or payload.get("status") != "ready":
            raise RuntimeError("Only the task's own ready report can request PR delivery.")
        session = self._sessions.get(commission_id)
        commission = await self._ledger.get(commission_id)
        tree_id = self._tree_of.get(commission_id)
        tree = await self._ledger.get_tree(tree_id) if tree_id is not None else None
        if tree is not None and tree.no_pr_any_more and tree.commission_id == commission_id:
            # Nothing is published, so nobody is asked whether it may be: the user is told why (``_note_pr_asked``).
            return
        if (
            session is None or not session.pr_repository or tree_id is None or commission is None
            or not commission.pr_auto_allowed or commission.parent_id is not None
        ):
            raise RuntimeError("This task has no permission to publish its changes as a GitHub PR.")

        current = self._permissions.current_run(commission_id)
        scope = GrantScope("host:github-pr", tree_id, session.pr_repository)
        decision = await self._permissions.check(
            commission_id, "github_pr", scope=scope, hold_once=True,
            detail={"tool": "publish_pull_request", "path": session.pr_repository},
            allow_on_auto=lambda: bool(commission.pr_auto_allowed),
        )
        if (
            not decision.allow or not self._permissions.grant_active(decision.grant_id)
            or not current() or self._held_by.get(session_id) != commission_id or session.closing
        ):
            self._permissions.release_grant(decision.grant_id)
            raise RuntimeError(decision.reason or "Permission to publish this PR is no longer active.")
        # Transfer this accepted report to the host-owned landing after the run ends.
        rules = self._permissions.current_rules(commission_id, "github_pr")
        session.pr_permit = lambda: rules() and self._tree_of.get(commission_id) == tree_id
        self._permissions.release_grant(decision.grant_id)

    async def _note_pr_asked(self, session_id: str, asked: bool) -> None:
        """Have the worktree of a commission landed by a pull request from here on where a report that it is done asks for one; either way again where a later one does not.

        On record with the worktree: a commission may end otherwise than by
        that report (with a later run that reports nothing, in another
        session, after it failed), and is not landed some other way by that,
        which nobody chose. The user is asked then (``REASON_PR_APPROVAL``).
        """
        commission_id = self._held_by.get(session_id)
        session, tree_id = self._sessions.get(commission_id), self._tree_of.get(commission_id)
        if session is None or tree_id is None:
            return
        try:
            # (Not whether this session was offered any: it may have gone on after its worktree could go by none.)
            row = await self._ledger.get_tree(tree_id)
            if row is None or row.commission_id not in (None, commission_id) or row.pr_url or not (row.pr_optional or row.pr_asked or not row.pr_repository):
                # Another's (of the one that started this task agent), or gone by one already, or to, as its project has it.
                return
            # (One that can go by none any more is noted to have asked all the same: the user is told, ``_no_pr_any_more``.)
            await self._ledger.update_tree(tree_id, pr_optional=int(bool(row.pr_repository) and not asked), pr_asked=int(asked))
        except Exception:
            if asked:
                # Not known to have asked, it might be landed otherwise: it is told, and reports again.
                raise
            logger.warning("noting that a report asked for no pull request failed; the user is asked", exc_info=True)

    async def _own_duty(self, session_id: str, duty: str) -> dict[str, Any] | None:
        """Write what a session says it takes on its card; returns what its task agent is told, if anything.

        Only a session with a card of its own to say it on: that of a
        project, or of a single commission. Not a task agent another one
        started, and not a copy,
        which is offered the parameter because it is opened with the
        tools of the session it was copied from. A line the user wrote
        stays, and the task agent is told so.
        """
        from config.prompts.prompts_nekopower_presets import CARD_DUTY_IS_THE_USERS, CARD_NOT_ITS_OWN

        commission = await self._ledger.get(self._at_work_in(session_id))
        if commission is None:
            return None
        session = await self._ledger.get_session(commission.session_id)
        if session is None:
            return None
        # (Of the kinds another session can address: neither a task agent
        # another one started nor a copy is one.)
        if session.kind not in _ADDRESSED_KINDS:
            return {"message": CARD_NOT_ITS_OWN}
        try:
            _kept, written = await self._ledger.write_card(session.id, by="self", duty=duty)
        except ValueError as exc:
            if str(exc) != "ended":
                raise
            # A session its task agent left: the card is the one it has where it works now.
            return {"message": CARD_NOT_ITS_OWN}
        return None if written else {"message": CARD_DUTY_IS_THE_USERS}

    def _is_externally_tainted(self, commission: Commission) -> bool:
        """Whether this commission, its session, or its parent ingested external untrusted content."""
        parent_id = commission.parent_id
        parent_sid = self._session_of.get(parent_id) if parent_id else None
        return (
            getattr(commission, "origin_trust_tier", "T0") == "T2"
            or commission.id in self._tainted_commissions
            or self._tainted_on_its_way(commission.id)
            or bool(parent_id) and self._tainted_on_its_way(parent_id)
            or bool(commission.session_id and commission.session_id in self._tainted_sessions)
            or bool(parent_id and parent_id in self._tainted_commissions)
            or bool(parent_sid and parent_sid in self._tainted_sessions)
        )

    def is_commission_tainted(self, commission: Commission) -> bool:
        """Public hook for host collaborators (such as ``SpaceKeeper``) to query live external taint."""
        return self._is_externally_tainted(commission)

    async def _cb_refresh_space_brief(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Return freshly assembled session instructions after in-turn compaction, or commit staged marks on ack."""
        commission_id = self._at_work_in(session_id)
        commission = await self._ledger.get(commission_id)
        if commission is None:
            return {}
        filter_paths = payload.get("filter_reread_paths") if isinstance(payload, dict) else None
        if isinstance(filter_paths, list):
            rev_managed = self._permissions._store.revision("managed_delivery")
            rev_workdir = self._permissions._store.revision("workdir_files")
            rev_outside = self._permissions._store.revision("outside_read")
            reread_managed = not await self._permissions.forbidden("managed_delivery")
            reread_workdir = reread_managed and (await self._permissions._store.mode("workdir_files") == "allow")
            reread_outside = reread_managed and (await self._permissions._store.mode("outside_read") == "allow")
            checked_paths: list[tuple[str, bool, bool]] = []
            workdir_raw = self._session_workdirs.get(commission.id) or commission.workdir
            workdir_path = Path(workdir_raw) if workdir_raw else None
            space_root_path = self._paths.space().root if self._space is not None else None
            if reread_managed and (reread_workdir or reread_outside):
                for item in filter_paths:
                    if not isinstance(item, str) or not item:
                        continue
                    item_path = Path(item)
                    in_space = bool(space_root_path is not None and is_inside(item_path, space_root_path))
                    inside = bool(workdir_path is not None and is_inside(item_path, workdir_path))
                    is_workdir_cat = in_space or inside
                    # N.E.K.O's own data in the working directory is read as what lies outside is, too.
                    is_outside_cat = not is_workdir_cat or (
                        not in_space
                        and await self._whose_data(commission.id, item, workdir_raw, writes=False, skips_records=True) == "host"
                    )
                    if (is_workdir_cat and not reread_workdir) or (is_outside_cat and not reread_outside):
                        continue
                    ruled = await self._rule_on_other_session(
                        commission.id, item, writes=False, names_only=False, inside=is_workdir_cat
                    )
                    if ruled is not None and not ruled.get("allow", False):
                        continue
                    checked_paths.append((item, is_workdir_cat, is_outside_cat))
            # Re-verify live permissions and tightening revisions after async session-record
            # lookups so settings tightened mid-loop cannot slip stale decisions through.
            reread_managed = not await self._permissions.forbidden("managed_delivery")
            reread_workdir = reread_managed and (await self._permissions._store.mode("workdir_files") == "allow")
            reread_outside = reread_managed and (await self._permissions._store.mode("outside_read") == "allow")
            if self._permissions._store.revision("managed_delivery") != rev_managed:
                reread_managed = False
                reread_workdir = False
                reread_outside = False
            else:
                if self._permissions._store.revision("workdir_files") != rev_workdir:
                    reread_workdir = False
                if self._permissions._store.revision("outside_read") != rev_outside:
                    reread_outside = False
            allowed_paths = [
                item
                for item, is_workdir_cat, is_outside_cat in checked_paths
                if reread_managed and (reread_workdir or not is_workdir_cat) and (reread_outside or not is_outside_cat)
            ]
            return {
                "allowed_paths": allowed_paths,
                "reread_managed_allowed": reread_managed,
                "reread_workdir_allowed": reread_workdir,
                "reread_outside_allowed": reread_outside,
            }
        ack_token = payload.get("ack_token") if isinstance(payload, dict) else None
        if isinstance(ack_token, str) and ack_token:
            staged = self._pending_compaction_fp.get(commission.id)
            if staged is not None and staged[0] == ack_token:
                self._pending_compaction_fp.pop(commission.id, None)
                if staged[2] is not None and payload.get("brief_applied", True) is True:
                    await self._record_space_marks(staged[1], staged[2])
                    overflow = staged[2].get("overflowed_by_scope") if isinstance(staged[2], dict) else None
                    if isinstance(overflow, dict):
                        self._snapshot_overflow_by_session[staged[1]] = overflow
                    else:
                        self._snapshot_overflow_by_session.pop(staged[1], None)
                staged_groups = staged[3] if len(staged) > 3 else ()
                if (
                    staged_groups
                    and self._gateway is not None
                    and payload.get("capabilities_applied") is True
                ):
                    self._gateway.commit_compaction_recovery(commission.id, staged_groups)
            return {"committed": True}
        # Invalidate any unacknowledged recovery token from a prior compaction cycle
        # so stale cycle-1 acks can never commit groups after cycle-2 compaction.
        self._pending_compaction_fp.pop(commission.id, None)
        kept = await self._ledger.get_session(commission.session_id or session_id)
        if kept is None:
            return {}
        template = await self._template_of(kept)
        roster = await self._roster(commission, kept, template)
        base = self._base_instructions(
            commission, with_gateway=self._gateway is not None, template=template, roster=roster
        )
        brief, fp = await self._space_brief_with_fingerprint(commission, rules_only=not template.remembers)
        # Compaction summarizes away earlier overflow prefetches, so allow fresh prefetch later.
        self._prefetched_by_session.pop(kept.id, None)
        reread_managed = not await self._permissions.forbidden("managed_delivery")
        reread_workdir = reread_managed and (await self._permissions._store.mode("workdir_files") == "allow")
        reread_outside = reread_managed and (await self._permissions._store.mode("outside_read") == "allow")
        result: dict[str, Any] = {
            "reread_managed_allowed": reread_managed,
            "reread_workdir_allowed": reread_workdir,
            "reread_outside_allowed": reread_outside,
            "reread_filter_supported": True,
        }
        if self._space is not None:
            result["space_root"] = str(self._paths.space().root)
        pending_recovery_groups: list[str] = []
        if self._gateway is not None:
            raw_compactions = payload.get("compactions") if isinstance(payload, dict) else None
            compactions = (
                raw_compactions
                if isinstance(raw_compactions, int) and not isinstance(raw_compactions, bool)
                else None
            )
            try:
                recovered_caps = await self._gateway.compaction_recovery_context(
                    commission.id,
                    compactions=compactions,
                    commit=False,
                    pending_out=pending_recovery_groups,
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - capability recovery is best-effort and must not drop the brief
                logger.warning("compaction capability recovery lookup failed", exc_info=True)
                recovered_caps = None
            if recovered_caps:
                result["recovered_capabilities"] = recovered_caps
        if brief is None:
            result["workspace_brief_unavailable"] = True
            if pending_recovery_groups:
                token = uuid.uuid4().hex
                self._pending_compaction_fp[commission.id] = (token, kept.id, None, tuple(pending_recovery_groups))
                result["ack_token"] = token
            return result
        if fp is not None or pending_recovery_groups:
            token = uuid.uuid4().hex
            self._pending_compaction_fp[commission.id] = (token, kept.id, fp, tuple(pending_recovery_groups))
            result["ack_token"] = token
        if brief:
            from nekopower.runtime.prompt import escape_system_prompt_boundary
            from utils.tokenize import count_tokens

            encoded_brief = escape_system_prompt_boundary(brief)
            result["instructions"] = f"{base}\n\n{encoded_brief}" if base else encoded_brief
            result["space_brief_tokens"] = await asyncio.to_thread(count_tokens, brief)
        else:
            result["instructions"] = base
            result["space_brief_tokens"] = 0
        result["instructions_encoded"] = True
        result["workspace_brief_unavailable"] = False
        return result

    async def _find_eligible_call_evidence(self, commission_id: str) -> tuple[str, str, float] | None:
        """Return the newest eligible completed ``(kind, target, completed_at)`` from ``host_calls``."""
        from nekopower.host.space.evidence import ELIGIBLE_CALL_AUDIT_KINDS, is_eligible_call_audit

        eligible_kinds = tuple(sorted(ELIGIBLE_CALL_AUDIT_KINDS))
        placeholders = ", ".join("?" for _ in eligible_kinds)

        def query(db: Any) -> tuple[str, str, float] | None:
            rows = db.execute(
                f"SELECT kind, target, status, ended_at, started_at FROM host_calls "
                f"WHERE commission_id = ? AND status = 'completed' "
                f"AND lower(trim(kind)) IN ({placeholders}) "
                f"AND substr(lower(trim(target)), 1, 23) != 'builtin:keyboard_mouse:' "
                f"AND lower(trim(target)) NOT LIKE 'host:enable:%' "
                f"ORDER BY COALESCE(ended_at, started_at) DESC, seq DESC LIMIT 32",
                (commission_id, *eligible_kinds),
            ).fetchall()
            for row in rows:
                if is_eligible_call_audit(row["kind"], row["target"], row["status"]):
                    completed_at = row["ended_at"] if row["ended_at"] is not None else row["started_at"]
                    if completed_at is None:
                        continue
                    return str(row["kind"]), str(row["target"]), float(completed_at)
            return None

        run_fn = getattr(self._ledger, "run", None)
        if not callable(run_fn):
            return None
        try:
            return await run_fn(query)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - best-effort call-audit lookup
            return None

    async def _cb_note_lesson(
        self, session_id: str, payload: dict[str, Any], action: _SessionAction | None = None,
    ) -> dict[str, Any] | None:
        commission = await self._ledger.get(self._at_work_in(session_id))
        if commission is None:
            return None
        if action is not None:
            action.require()
            action.record.scope_ref = commission.session_id
        if payload.get("category") == "feedback":
            # A correction or approval from the user is a task preference. It is
            # an inference, so it takes effect once the same thing was seen twice.
            from config.nekopower_settings import PREFERENCE_INFERRED_THRESHOLD

            pref = await self._preferences.observe(
                feedback_text(payload), lanlan_name=commission.lanlan_name, source_commission=commission.id
            )
            await self._ledger.append_event(commission.id, "feedback", dict(payload))
            if pref is None:
                return {"message": "filed as a task preference"}
            if pref.active:
                return {"message": f"filed as a task preference (active; {pref.observations} sightings)"}
            return {
                "message": (
                    f"filed as a task preference (inferred; {pref.observations}/"
                    f"{PREFERENCE_INFERRED_THRESHOLD} sightings before active)"
                )
            }
        if commission.session_id:
            pending_gen = self._unpersisted_tainted_sessions.get(commission.session_id)
            if pending_gen is not None:
                await self._persist_session_taint(commission.session_id, True, gen=pending_gen)
        tainted = self._is_externally_tainted(commission)
        if not tainted:
            if await self._ledger.commission_is_space_tainted(commission.id):
                if commission.session_id:
                    self._tainted_sessions.add(commission.session_id)
                tainted = True
        # Re-check in-memory taint synchronously after the final await so any
        # concurrent external tool completion during ledger lookup cannot be missed.
        tainted = tainted or self._is_externally_tainted(commission)
        if action is not None:
            action.require()
        call_ev: tuple[str, str, float] | None = None
        if not tainted and not payload.get("evidence"):
            call_ev = await self._find_eligible_call_evidence(commission.id)
        if action is not None:
            action.require()
        session_topic = self._get_session_topic(commission.session_id or session_id)
        raw_topic = payload.get("topic")
        if isinstance(raw_topic, str) and raw_topic.strip() and (commission.session_id or session_id):
            from nekopower.host.paths import normalize_topic_slug

            self._remember_session_topic(commission.session_id or session_id, normalize_topic_slug(raw_topic))
        if self._lessons is self._space and self._space is not None:
            message = await self._space.submit(
                commission,
                payload,
                external_tainted=tainted,
                before_write=action.require if action is not None else None,
                check_tainted=lambda: self._is_externally_tainted(commission),
                call_evidence=call_ev,
                default_topic=session_topic,
            )
        else:
            message = await self._lessons.submit(commission, payload)
        return {"message": message} if message else None

    async def _cb_web_search(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        commission = await self._ledger.get(self._at_work_in(session_id))
        if commission is None:
            raise RuntimeError("unknown commission")
        queries = list(_search_queries(payload))
        capability = f"plugin:{WEB_SEARCH_PLUGIN_ID}:{WEB_SEARCH_ENTRY_ID}"
        ruled = self._search_rulings.pop(commission.id, None)
        if ruled is not None and ruled[0] == tuple(queries) and asyncio.get_running_loop().time() <= ruled[2]:
            # Ruled on before the call was made (a task agent in dsh): the
            # user was asked then, if they had to be. Only for what they
            # were asked about: an allowance for once is not another search's.
            decision = ruled[1]
        else:
            if ruled is not None:
                self._permissions.release_grant(ruled[1].grant_id)
            decision = await self._search_permission(commission)
        refusal = decision.reason
        if not self._registry.plugins_enabled():
            refusal = refusal if (not decision.allow and refusal) else await self._web_search_off_reason(commission.id)
        elif decision.allow and not self._permissions.grant_active(decision.grant_id):
            refusal = DENIED_BY_SETTINGS
        if refusal is not None:
            self._permissions.release_grant(decision.grant_id)
            await self._ledger.append_event(
                commission.id, "capability_denied", {"capability": capability, "reason": refusal}
            )
            raise RuntimeError(refusal)
        gate = asyncio.Semaphore(_WEB_SEARCH_PARALLEL)

        async def one(query: str) -> dict[str, Any]:
            async with gate:
                outcome = await audited_run_entry(
                    self._ledger, self._runner,
                    commission_id=commission.id,
                    plugin_id=WEB_SEARCH_PLUGIN_ID,
                    entry_id=WEB_SEARCH_ENTRY_ID,
                    args={"query": query},
                    lanlan_name=commission.lanlan_name,
                    conversation_id=commission.conversation_id,
                    latest_user_request=commission.user_text,
                    still_wanted=lambda: self._registry.plugins_enabled() and self._permissions.grant_active(decision.grant_id),
                )
            if not outcome.success:
                raise RuntimeError(f"web search failed: {outcome.error or 'the web_search plugin is not available'}")
            data = outcome.data if isinstance(outcome.data, dict) else {}
            sources = []
            for item in data.get("results") or []:
                if isinstance(item, dict) and item.get("url"):
                    source = {"url": str(item["url"])}
                    if item.get("title"):
                        source["title"] = str(item["title"])
                    if item.get("snippet"):
                        source["snippet"] = str(item["snippet"])
                    sources.append(source)
            result: dict[str, Any] = {"query": query, "sources": sources}
            if isinstance(data.get("summary"), str) and data["summary"].strip():
                result["answer"] = data["summary"]
            return result

        try:
            results = list(await asyncio.gather(*(one(query) for query in queries)))
            self._mark_tainted(commission.id, commission.session_id)
            return {"results": results}
        finally:
            self._permissions.release_grant(decision.grant_id)
