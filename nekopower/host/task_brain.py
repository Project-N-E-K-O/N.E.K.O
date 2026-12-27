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

"""The task brain: dispatch, query and reports (design section 6).

The main dialogue forgets: its session is replaced every ten turns or so. The
task brain is what remembers. It lives in the host, keeps every commission in
the ledger and decides who gets a commission done.

``dispatch`` takes one sentence from her. New work, an addition, a change of
mind, a stop request and the answer to a task agent's question all arrive this
way; which commission a sentence is about is worked out against the ledger.
It waits for the first round only:

* first round (waited for, local): is it a stop request, an answer, an
  addition or a repeat; are there candidate plugins; can a task agent be
  started. The receipt says one of: already under way, nothing can do this,
  accepted (or stopped / passed on, for sentences about an existing
  commission). If it takes longer than ``DISPATCH_FIRST_ROUND_SECONDS`` the
  receipt is "received" and the conclusion follows as a report.
* second round (not waited for): choose a plugin entry and call it, or hand
  over to a task agent. Plugins come first. If this round overturns the
  receipt (accepted, but nothing can do it; or it repeats something after
  all), she is told at once through a ``correction`` report.

``query`` never asks a model. It answers "what is going on" from the ledger
alone, and "can this be done" with the same local matching the first round
uses, without filing anything.

``check_turn`` looks at a turn in which she called no task tool (design
section 6.4). It has no say of its own: only what she said counts. When she
agreed to do something it is dispatched for her; when she said it cannot be
done although it can, or that it is done although no task says so, she is
told and puts it right herself. A turn that does not look like a request is
not checked at all, and a checked turn costs one call of the small model.

Calling a plugin entry directly keeps what the user-plugin channel does today
with ``delivery``, ``result_kind``, ``expires_in_s``, ``llm_result_fields``,
deferred results, ``needs_confirmation`` and ``clarify``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Collection, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from typing import Any

from nekopower.host import call_audit
from nekopower.host.capabilities import MCP_ADAPTER_PLUGIN_ID, CapabilityRegistry, McpDenial, capabilities_of_plugin, mcp_entry_forbidden
from nekopower.host.decision import (
    DecisionModel,
    DecisionRequest,
    Selection,
    SplitTaskContext,
    Triage,
    commission_text,
    find_duplicate,
    is_capability_question,
    looks_like_a_task,
    quote_data,
)
from nekopower.host.disk_space import DiskGate, DiskShortage
from nekopower.host.ledger import ACTIVE_STATUSES, ANOTHER_RUN_REFUSAL, ENDED_STATUSES, TOLD_SINCE_REFUSAL, UNDER_WAY_STATUSES, Commission, Ledger
from nekopower.host.permissions import has_github_pr_keyword
from nekopower.host.permissions import DENIED_BY_USER, GrantScope, PermissionGate, PermissionStore
from nekopower.host.plugin_runs import (
    PluginRunner,
    RunOutcome,
    audited_run_entry,
    describe_result,
    plugin_terminal_status,
    resolve_delivery_mode,
    resolve_result_contract,
)
from nekopower.host.preferences import PreferenceStore, describe_stop, preference_kind, stop_tendency_prefix
from nekopower.host.reports import CHANNEL_PLUGIN, Reporter
from nekopower.host.selection import find_entry, similarity, visible_entries

logger = logging.getLogger(__name__)


_DIRECT_STATUS = {"completed": "done", "blocked": "blocked", "failed": "failed"}
BIND_TASK_ENTRY = "bind_task"

@dataclass(slots=True)
class Receipt:
    """What a dispatch is answered with."""

    # "accepted", "received", "duplicate", "no_capability", "stopped", "told",
    # "answered", "ambiguous", "nothing_active", "unclear_answer" or "stop_failed".
    kind: str
    commissions: list[Commission] = field(default_factory=list)
    # For "no_capability": disabled, not_installed, not_enabled, denied, no_match, low_disk or
    # low_disk_project.
    reason: str = ""
    # What the words of the reason are filled with (for low_disk: which disk, what is left on it).
    reason_words: dict[str, str] = field(default_factory=dict)
    model_calls: int = 0
    # Whether what the sentence does with the work there is could not be
    # told in time (``Triage.unread``): it was taken for new work, and the
    # receipt says so.
    unread: bool = False
    # Whether an answer that chose "always" or "session" allowed the one
    # request alone (``Triage.narrowed``): the receipt says the buttons do more.
    narrowed: bool = False
    # For "ambiguous" where words cannot tell which (several requests for
    # approval, questions that offer the same answers; ``Triage.by_buttons``):
    # the receipt says the buttons on each question tell which.
    by_buttons: bool = False
    # For "stop_failed" (the commissions it could not stop): those it did stop,
    # and those it stopped though what they were running could not all be told
    # to end.
    stopped: list[Commission] = field(default_factory=list)
    unconfirmed: list[Commission] = field(default_factory=list)
    # For "stopped" and "stop_failed": what of the project's, familiar's or
    # plugin's work of those it stopped goes on, not stopped, as the stop
    # meant the items it named and the reading was not shown these
    # (``Triage.left_running``). The receipt says they go on.
    left_running: list[Commission] = field(default_factory=list)
    # For "answered" when the same utterance also bundled an independent new
    # task (``Triage.also_new``): the receipt of dispatching that new task.
    also_receipt: Receipt | None = None
    # True when a bundled unrelated request was noticed alongside an answer that
    # was ambiguous, unclear, non-permission, or failed to dispatch cleanly, so
    # the separate request was not filed.
    also_new_not_dispatched: bool = False

    @property
    def first(self) -> Commission | None:
        """The commission the receipt is about first: one it names, else one it stopped."""
        for items in (self.commissions, self.unconfirmed, self.stopped):
            if items:
                return items[0]
        return None

    @property
    def commission_id(self) -> str | None:
        return self.first.id if self.first else None

    def text(self, lang: str = "en") -> str:
        """Return the receipt as the line the main dialogue model reads."""
        return render_receipt(self, lang)


@dataclass(slots=True)
class QueryAnswer:
    """What a query is answered with."""

    text: str
    # The commissions listed, most relevant first.
    commissions: list[Commission] = field(default_factory=list)
    # For a "can this be done" query: True, False, or None when it was not
    # asked or cannot be told without a model.
    can_do: bool | None = None
    reason: str = ""
    model_calls: int = 0


@dataclass(slots=True)
class TurnCheck:
    """What a turn check did."""

    # "skipped" when the turn was not checked, else the verdict: "none",
    # "unable", "promised" or "claimed_done".
    verdict: str
    # Why a turn was not checked: "disabled", "empty", "no_capability" or
    # "gate". Or why nothing followed its verdict: "stopped", when everything
    # was stopped while the turn was being judged; "low_disk", when she said
    # it cannot be done and no new work is begun for want of disk space;
    # "builtin", when it was
    # something she can do herself but main_server sent no turn to hold it
    # against (never dispatched to an agent).
    skipped: str = ""
    # What followed: "" (nothing), "corrected" (she was told and puts it right),
    # "asked" (she said something is done right after being told what is:
    # she is asked to put it right if she meant something else),
    # "dispatched" (filed for her), "handoff_settings" (handed to
    # main_server's self_settings turn check), or "handoff_builtin" (a
    # "builtin" verdict handed back to main_server).
    action: str = ""
    task: str = ""
    receipt: Receipt | None = None
    model_calls: int = 0
    scope: str = ""
    raw_scope: str = ""
    promoted_by_guard: bool = False


# Receipts of a dispatch made for her that she has to act on at once.
_RECEIPTS_TO_ACT_ON = frozenset({"no_capability", "ambiguous", "unclear_answer", "stop_failed"})
# Receipts that say her sentence was taken up. Not "duplicate" (it was under
# way already) nor "nothing_active": nothing was handed over then.
_RECEIPTS_HANDED_OVER = frozenset({"accepted", "received", "stopped", "told", "answered"})

# Told about a direct plugin call's progress: ``(commission, update)``.
ProgressListener = Callable[[Commission, dict[str, Any]], None]


def prompt_language(lang: Any) -> str:
    """Return the key of the prompt tables for any language code (``zh-CN`` gives ``zh``)."""
    from config.prompts._locale import normalize_prompt_locale

    return normalize_prompt_locale(lang)


def _texts(table: dict[str, Any], lang: str) -> Any:
    from config.prompts.prompts_sys import _loc

    return _loc(table, prompt_language(lang))


def status_word(status: str, lang: str) -> str:
    from config.prompts.prompts_nekopower_brain import COMMISSION_STATUS_WORDS

    return _texts(COMMISSION_STATUS_WORDS, lang).get(status, status)


def pending_question_text(commission: Commission, lang: str = "en") -> str:
    """Return what a waiting commission asks the user, in a few words; empty if nothing."""
    question = commission.question()
    if not question:
        return ""
    if question.get("kind") == "permission":
        # What is to be allowed and the answers on offer: the category alone
        # ("run_command") tells the user nothing to decide by.
        from nekopower.host.reports import describe_permission

        return describe_permission(question, lang, spoken=True)
    asked = question.get("question") or question.get("category") or ""
    if not asked and isinstance(question.get("questions"), list) and question["questions"]:
        first = question["questions"][0]
        asked = first.get("question", "") if isinstance(first, dict) else str(first)
    return str(asked or "")


def waiting_row(head: str, commission: Commission, frame: str, lang: str) -> str:
    """Return the line of a commission that waits for the user: ``head``, then what it asks.

    ``frame`` is the words the question is put in (``{question}``). Empty
    when the commission asks nothing that can be put in words.
    """
    from config.nekopower_settings import QUERY_PERMISSION_ROW_MAX_TOKENS, QUERY_ROW_MAX_TOKENS
    from utils.tokenize import count_tokens, truncate_to_tokens

    question = commission.question() or {}
    if question.get("kind") != "permission":
        asked = pending_question_text(commission, lang)
        return truncate_to_tokens(f"{head} {frame.format(question=asked)}", QUERY_ROW_MAX_TOKENS) if asked else ""
    from nekopower.host.reports import describe_permission

    # What is to be allowed gives way, not the answers on offer after it: the
    # line is fitted before the cap is applied, so the cap takes nothing.
    room = QUERY_PERMISSION_ROW_MAX_TOKENS - count_tokens(f"{head} {frame.format(question='')}") - 2
    asked = describe_permission(question, lang, max_tokens=room, spoken=True)
    return truncate_to_tokens(f"{head} {frame.format(question=asked)}", QUERY_PERMISSION_ROW_MAX_TOKENS)


_MIN_SHORT_ID_LEN = 6


def _common_prefix_len(first: str, second: str) -> int:
    """Return the length of the longest common prefix of two strings."""
    limit = min(len(first), len(second))
    idx = 0
    while idx < limit and first[idx] == second[idx]:
        idx += 1
    return idx


def _short_id_for(target_id: str, commissions: Sequence[Commission], *, min_len: int = _MIN_SHORT_ID_LEN) -> str:
    """Return the minimal unambiguous prefix for ``target_id`` in O(N) time."""
    low = target_id.casefold()
    max_lcp = 0
    for item in commissions:
        if item.id == target_id:
            continue
        other = item.id.casefold()
        if other == low:
            max_lcp = len(low)
            break
        lcp = _common_prefix_len(low, other)
        if lcp > max_lcp:
            max_lcp = lcp
    length = min(len(target_id), max(1, min_len, max_lcp + 1))
    return target_id[:length]


def _short_ids(commissions: Sequence[Commission], *, min_len: int = _MIN_SHORT_ID_LEN) -> dict[str, str]:
    """Return minimal unambiguous prefix IDs (at least ``min_len`` chars) in O(N log N) time."""
    unique_ids = list(dict.fromkeys(item.id for item in commissions))
    if not unique_ids:
        return {}
    floor = max(1, min_len)
    if len(unique_ids) == 1:
        cid = unique_ids[0]
        return {cid: cid[: min(len(cid), floor)]}
    ordered = sorted(((cid.casefold(), cid) for cid in unique_ids), key=lambda pair: pair)
    result: dict[str, str] = {}
    count = len(ordered)
    for idx, (low, cid) in enumerate(ordered):
        max_lcp = 0
        if idx > 0:
            max_lcp = max(max_lcp, _common_prefix_len(low, ordered[idx - 1][0]))
        if idx + 1 < count:
            max_lcp = max(max_lcp, _common_prefix_len(low, ordered[idx + 1][0]))
        length = min(len(cid), max(floor, max_lcp + 1))
        result[cid] = cid[:length]
    return result


def whole_lines_within(
    lines: list[str],
    max_tokens: int,
    more: str,
    *,
    extra_omitted: int = 0,
) -> list[str]:
    """Return the lines that fit in ``max_tokens`` whole, then a line saying how many are not listed.

    ``more`` is that last line, with ``{count}`` for the number of commission
    lines (those that begin with ``- ``) left out plus ``extra_omitted`` items
    already omitted before calling this helper. No line is cut short: half
    a line could be a question without the answers on offer. Lines that all
    fit come back as they are (with ``more`` appended when ``extra_omitted > 0``).
    """
    from utils.tokenize import count_tokens

    extra = max(0, int(extra_omitted))
    if extra == 0:
        if count_tokens("\n".join(lines)) <= max_tokens:
            return lines
    else:
        with_extra = [*lines, more.format(count=extra)]
        if count_tokens("\n".join(with_extra)) <= max_tokens:
            return with_extra
    room = max_tokens - count_tokens(more.format(count=len(lines) + extra)) - 1
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = count_tokens(line) + 1
        if used + cost > room:
            break
        kept.append(line)
        used += cost
    left_out = sum(1 for line in lines[len(kept):] if line.startswith("- "))
    while kept and not kept[-1].startswith("- "):
        # A heading whose lines were all left out says nothing.
        kept.pop()
    return [*kept, more.format(count=left_out + extra)]


def render_receipt(receipt: Receipt, lang: str) -> str:
    """Return a receipt as text, in the given language."""
    from config.nekopower_settings import RECEIPT_LEFT_RUNNING_TITLES
    from config.prompts.prompts_nekopower_brain import NO_CAPABILITY_REASONS, RECEIPT_TEXTS

    templates = _texts(RECEIPT_TEXTS, lang)
    first = receipt.commissions[0] if receipt.commissions else None
    title = first.title if first else ""
    note = f" {templates['unread']}" if receipt.unread else ""
    if receipt.narrowed:
        note += f" {templates['narrowed']}"
    if receipt.left_running:
        named = templates["joined"].join(item.title for item in receipt.left_running[:RECEIPT_LEFT_RUNNING_TITLES])
        count = len(receipt.left_running)
        if count > RECEIPT_LEFT_RUNNING_TITLES:
            named = templates["left_running_more"].format(
                titles=named, count=count, more=count - RECEIPT_LEFT_RUNNING_TITLES
            )
        note += " " + templates["left_running"].format(titles=named)
    if receipt.also_new_not_dispatched:
        note += f" {templates['also_new_not_dispatched']}"
    if receipt.kind == "no_capability":
        reason = _texts(NO_CAPABILITY_REASONS, lang).get(receipt.reason) or receipt.reason
        if receipt.reason_words:
            reason = reason.format(**receipt.reason_words)
        return templates["no_capability"].format(reason=reason) + note
    if receipt.kind == "duplicate" and first is not None:
        return templates["duplicate"].format(title=title, status=status_word(first.status, lang)) + note
    if receipt.kind == "ambiguous":
        candidates = "\n".join(
            f"- {commission.title} ({status_word(commission.status, lang)})" for commission in receipt.commissions
        )
        said = templates["ambiguous"].format(candidates=candidates)
        if receipt.by_buttons:
            said = f"{said} {templates['by_buttons']}"
        return said + note
    if receipt.kind == "stop_failed":
        said = []
        for key, items in (
            ("stopped", receipt.stopped),
            ("stop_unconfirmed", receipt.unconfirmed),
            ("stop_failed", receipt.commissions),
        ):
            if items:
                said.append(templates[key].format(title=templates["joined"].join(item.title for item in items)))
        return " ".join(said) + note
    if receipt.kind == "stopped" and len(receipt.commissions) > 1:
        title = templates["joined"].join(commission.title for commission in receipt.commissions)
    template = templates.get(receipt.kind)
    if template is None:
        return receipt.kind
    # Attach notes about the answered task (e.g. narrowed permission) before the
    # separate ``also_new`` receipt so they clearly describe the first task.
    rendered = template.format(title=title) + note
    if receipt.also_receipt is not None:
        rendered += templates["also_new"].format(receipt=render_receipt(receipt.also_receipt, lang))
    return rendered


async def _turn_check_text(value: str, budget: int) -> str:
    from utils.tokenize import atruncate_to_tokens, truncate_to_tokens

    text = " ".join(str(value or "").split())
    # The ACK has only been scheduled at this point. Encoding a long paste
    # synchronously can stall that ACK and every other role on the loop.
    # Length selects the executor only. Both paths apply the same token cap.
    if len(text) > budget:
        return await atruncate_to_tokens(text, budget)
    return truncate_to_tokens(text, budget)


class _CancelNotTaken(RuntimeError):
    """The plugin server did not take the cancel of every run of a stopped commission (the next stop asks again)."""


class NotThisRun(RuntimeError):
    """The run a stop was meant for is not the run of its commission any more: nothing was stopped (``TaskBrain.abort``)."""


class ToldMoreSince(RuntimeError):
    """What the user took back was told more after that: nothing was stopped (``TaskBrain.abort``)."""


class TaskBrain:
    """Dispatch, query and reports. See the module docstring."""

    def __init__(
        self,
        *,
        ledger: Ledger,
        preferences: PreferenceStore,
        registry: CapabilityRegistry,
        runner: PluginRunner,
        decision: DecisionModel,
        reporter: Reporter,
        permission_store: PermissionStore,
        permissions: PermissionGate,
        task_agents: Any = None,
        enabled: Callable[[], bool] | None = None,
        on_progress: ProgressListener | None = None,
        disk_gate: DiskGate | None = None,
    ) -> None:
        self._on_progress = on_progress
        self._disk_gate = disk_gate
        self._ledger = ledger
        self._preferences = preferences
        self._registry = registry
        self._runner = runner
        self._decision = decision
        self._reporter = reporter
        self._permission_store = permission_store
        self._permissions = permissions
        self._task_agents = task_agents
        self._enabled = enabled
        self._tasks: set[asyncio.Task[Any]] = set()
        # Stops under way. Not cancelled on close like the rest: they are
        # waited for, so a stop asked for is carried out.
        self._stopping: set[asyncio.Task[Any]] = set()
        # Raised by ``drop_pending_dispatches``; a first round that began
        # before the raise files nothing.
        self._dispatch_generation = 0
        # Character -> when her question about her tasks was last answered
        # with one that is done (ledger clock). Taken by the next turn check
        # for her: what she says is done in that turn may be about those.
        self._status_answered_at: dict[str, float] = {}
        # commission id -> its second round or direct plugin call.
        self._work: dict[str, asyncio.Task[Any]] = {}
        self._deferred_timers: dict[str, asyncio.TimerHandle] = {}
        self._closed = False

    # -- helpers ----------------------------------------------------------

    def _spawn(self, coroutine: Any, *, commission_id: str | None = None) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if commission_id is not None:
            self._work[commission_id] = task

            def forget(done: asyncio.Task[Any], cid: str = commission_id) -> None:
                if self._work.get(cid) is done:
                    del self._work[cid]

            task.add_done_callback(forget)
        return task

    def drop_pending_dispatches(self) -> None:
        """Make every dispatch still in its first round end without filing a commission.

        Called when everything is stopped: such a dispatch has no commission
        yet, so stopping the commissions under way would miss it, and it
        would start its work right after the stop. Likewise what the task
        agents' host does by itself in sessions nothing is at work in
        (summing one up): no commission stands for it either, and it makes
        no model request after a stop.
        """
        self._dispatch_generation += 1
        drop_idle_work = getattr(self._task_agents, "drop_idle_work", None)
        if drop_idle_work is not None:
            drop_idle_work()

    async def settle(self) -> None:
        """Wait for everything running in the background (second rounds, calls)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # Yield once before looking at the set again. Since Python 3.12, gather() over
            # tasks that are all done completes without yielding, so the done-callbacks those
            # tasks queued (the set's discard, and any that start follow-up work) would never
            # run and this loop would spin forever.
            await asyncio.sleep(0)
        if self._task_agents is not None:
            await self._task_agents.settle()

    def _is_enabled(self) -> bool:
        if self._closed:
            return False
        return self._switched_on()

    def _switched_on(self) -> bool:
        """Whether NekoPower is switched on, whatever this brain itself is doing (``_is_enabled``)."""
        if self._enabled is None:
            return True
        try:
            return bool(self._enabled())
        except Exception:  # noqa: BLE001 - an unreadable switch counts as off
            return False

    async def _task_agent_available(self) -> bool:
        if self._task_agents is None:
            return False
        available, _reason = await self._task_agents.available()
        return available

    async def _disk_shortage(self) -> DiskShortage | None:
        """Return the full disk that keeps any new work from beginning; the user is not told of it."""
        return await self._disk_gate.shortage() if self._disk_gate is not None else None

    async def room_to_work(self, commission: Commission) -> bool:
        """``_room_to_work``, for work that comes in other than through her (the agency).

        Without room it is put down as failed, why with it, and she is not
        told: it is told of to nobody (``delivery`` ``silent``), and the user
        reads what became of it where they said it.
        """
        return await self._room_to_work(commission, tell=False)

    async def _room_to_work(self, commission: Commission, *, tell: bool = True) -> bool:
        """Whether the disks a commission is to work on have room, once it is known where that is.

        Its project is only settled as it is handed to a task agent, after
        the sentence was taken. Without room it is put down as what nothing
        can do, and she is told why (unless ``tell`` is False).
        """
        if self._disk_gate is None:
            return True
        session = None
        if commission.session_id:
            try:
                session = await self._ledger.get_session(commission.session_id)
            except Exception:  # noqa: BLE001 - where it works cannot be told: that holds nothing up
                logger.warning("the session of commission %s could not be read", commission.id, exc_info=True)
        short = await self._disk_gate.refuse(
            commission.lanlan_name,
            project=commission.project or (session.project if session is not None else None),
            directories=(commission.workdir, session.workdir if session is not None else None),
        )
        if short is None:
            return True
        why = f"too little room on {short.disk}"
        if not tell:
            await self._ledger.transition(commission.id, "failed", reason=f"nothing can do this: {why}")
            return False
        await self._overturn_no_capability(commission, why, reason=short.reason, words=short.words())
        return False

    async def _no_capability_reason(self) -> str:
        """Say why nothing can take a task: not installed, not switched on, forbidden."""
        if await self._permission_store.mode("plugin_entry") == "deny":
            return "denied"
        summary = await self._registry.summary()
        if summary.installed == 0:
            return "not_installed"
        if not summary.enabled or summary.routable == 0:
            return "not_enabled"
        return "no_match"

    async def _request(self, text: str, user_text: str, lanlan_name: str, lang: str) -> DecisionRequest:
        under_way = await self._ledger.select(lanlan_name=lanlan_name, statuses=ACTIVE_STATUSES)
        # Task agents started by task agents are their parents' business (as in
        # ``query``): she never dispatched them, so a stop, a repeat or an
        # addition is not about them. Their questions reach the user, though,
        # so an answer can be.
        active = [item for item in under_way if item.parent_id is None]
        children = [item for item in under_way if item.parent_id is not None]
        answerable = [item for item in children if item.status == "waiting_user"]
        recent = await self._recently_over(lanlan_name)
        # Plugin entries forbidden in the permission settings are not offered
        # to the decision model at all, so none is called directly either.
        # Asking modes keep the entry discoverable; direct execution obtains
        # the same approval as a tool call through the gateway.
        plugins_forbidden = await self._permission_store.mode("plugin_entry") == "deny"
        # A plugin still in development in the workbench is the familiars' to
        # call, not the decision model's to select.
        return DecisionRequest(
            dispatch_text=text,
            user_text=user_text,
            lang=lang,
            plugins=[] if plugins_forbidden else await self._without_denied_mcp(
                await self._registry.plugins(include_in_development=False)
            ),
            active=active,
            answerable=answerable,
            children=children,
            familiars=await self._familiars([*active, *children, *recent], lang),
            recent=recent,
            task_agent_available=await self._task_agent_available(),
        )

    async def _familiars(self, commissions: list[Commission], lang: str) -> dict[str, str]:
        """Return what the user calls the familiar of each session these are worked on or were handed on in, by session id.

        Its role as the interface names it in the user's language, and the
        title on its card when it has one (``Scout cat "links"``): what the
        user says of a familiar when they mean its work.
        """
        from config.prompts.prompts_nekopower_brain import ROLE_NAMES

        roles = _texts(ROLE_NAMES, lang)
        named: dict[str, str] = {}
        wanted = {item for commission in commissions for item in (commission.session_id, commission.handed_by) if item}
        found = await self._ledger.get_sessions(wanted)
        for session_id in wanted:
            session = found.get(session_id)
            if session is None:
                continue
            role = roles.get(session.preset or "", session.preset or "familiar")
            # The title quoted as the rest of what the host did not write
            # (``decision.quote_data``): quotes and line breaks within it
            # cannot end it.
            named[session_id] = f"{role} {quote_data(session.title)}" if session.title else role
        return named

    async def _recently_over(self, lanlan_name: str) -> list[Commission]:
        """Return her commissions a task agent worked on that are over and not long so, newest first.

        What a sentence that adds something can go on with (``decision.LexicalDecisionModel.read_under_way``):
        done, failed or stopped within ``FOLLOW_UP_RECENT_SECONDS``, her own
        (not one a task agent started for itself), and worked on in a session
        that is gone on with (``Ledger.goes_on_in``: a session of one
        commission is not from the eighth day on, however far the guess by
        words is set to reach; nor is one whose task agent the user
        dismissed, also where the commission was carried on in a copy of
        it, which what follows it up is moved out of).
        """
        from config.nekopower_settings import FOLLOW_UP_RECENT_SECONDS, FOLLOW_UP_ROWS

        # Newest by when they ended, which is when they last changed.
        ended = await self._ledger.ended_lately(
            lanlan_name, since=self._ledger._clock() - FOLLOW_UP_RECENT_SECONDS, limit=FOLLOW_UP_ROWS
        )
        # One look for each session, not for each commission: they are few (at most ``FOLLOW_UP_ROWS``).
        alive: dict[str, bool] = {}
        goes_on: list[Commission] = []
        for item in ended:
            session_id = item.session_id or ""
            if session_id not in alive:
                # (Hers every one, so of the kind that is moved out of a copy it was carried on in.)
                alive[session_id] = await self._ledger.goes_on_in(session_id)
            if alive[session_id]:
                goes_on.append(item)
        return goes_on

    async def _denied_mcp(self) -> McpDenial:
        """Return the MCP server settings as of now."""
        snapshot = await self._permission_store.snapshot()
        servers = {str(name): str(mode) for name, mode in (snapshot.get("mcp_servers") or {}).items()}
        category = str((snapshot.get("categories") or {}).get("mcp_server") or "")
        return McpDenial(servers=servers, category=category)

    async def _without_denied_mcp(self, plugins: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Leave out the MCP tools of servers the permission settings forbid.

        "Deny" holds everywhere, the direct route included: a server set to
        "deny" is not reached by her dispatches either, nor through the
        adapter's entries that can reach any server.
        """
        denial = await self._denied_mcp()
        kept: list[dict[str, Any]] = []
        for plugin in plugins:
            if plugin.get("id") != MCP_ADAPTER_PLUGIN_ID:
                kept.append(plugin)
                continue
            # The chooser and both execution routes use the same verified server identities.
            allowed_ids = {
                item.entry_id for item in capabilities_of_plugin(plugin)
                if item.available and (item.permission != "mcp_server" or not denial.server_denied(item.permission_key or ""))
            }
            entries = plugin.get("entries") or []
            allowed = [entry for entry in entries if isinstance(entry, dict) and entry.get("id") in allowed_ids]
            if len(allowed) == len(entries):
                kept.append(plugin)
                continue
            trimmed = {**plugin, "entries": allowed}
            # Kept only while something routable is left: hidden entries alone
            # would still make the plugin look able to take the task.
            if visible_entries(trimmed):
                kept.append(trimmed)
        return kept

    # -- dispatch ---------------------------------------------------------

    async def dispatch(
        self,
        text: str,
        *,
        lanlan_name: str,
        user_text: str = "",
        conversation_id: str | None = None,
        lang: str = "en",
        source: str = "dispatch",
        generation: int | None = None,
        source_message_ref: str | None = None,
        input_mode: str = "",

    ) -> Receipt:
        """Take one sentence from her and return the receipt of the first round.

        The user's original words can authorize the task agent to publish a PR.
        Choosing to publish belongs to the task agent.

        ``source`` is ``dispatch`` when she called the tool herself and
        ``promised`` when the sentence is filed for her after she agreed to do
        something out loud.

        ``generation`` is the count of "everything was stopped" the caller
        saw when what led to this dispatch began; left out, it is read here.
        A dispatch that began before a stop files nothing after it.
        """
        from config.nekopower_settings import (
            DISPATCH_FIRST_ROUND_SECONDS,
            DISPATCH_TEXT_MAX_TOKENS,
            DISPATCH_USER_TEXT_MAX_TOKENS,
        )
        from utils.tokenize import truncate_to_tokens

        # A turn in which she dispatches is not checked: an answer she got
        # in it must not carry over to the next turn's check.
        self._status_answered_at.pop(lanlan_name, None)
        # Read before the first round is scheduled: it only starts when the
        # loop gets to it, and a stop in between must still reach it.
        if generation is None:
            generation = self._dispatch_generation
        lang = prompt_language(lang)
        if not self._is_enabled():
            return Receipt(kind="no_capability", reason="disabled")
        raw_dispatch_text = str(text)
        raw_user_text = str(user_text or "")
        text = truncate_to_tokens(" ".join(raw_dispatch_text.split()), DISPATCH_TEXT_MAX_TOKENS)
        user_text = truncate_to_tokens(raw_user_text.strip(), DISPATCH_USER_TEXT_MAX_TOKENS)
        if not text:
            return Receipt(kind="nothing_active")

        first_kwargs: dict[str, Any] = {}
        if input_mode:
            first_kwargs["input_mode"] = input_mode
        if raw_user_text:
            first_kwargs["raw_user_text"] = raw_user_text
        first = self._spawn(
            self._first_round(
                text,
                user_text,
                lanlan_name,
                conversation_id,
                lang,
                source,
                generation,
                source_message_ref,
                **first_kwargs,
            )
        )
        done, _pending = await asyncio.wait({first}, timeout=DISPATCH_FIRST_ROUND_SECONDS)
        if done:
            return first.result()

        # Too slow to wait for. She is told "received" now and the conclusion
        # when there is one, an acceptance included: that is when she learns
        # the commission's id. The second round follows either way.
        def late(task: asyncio.Task[Receipt]) -> None:
            if task.cancelled():
                return
            error = task.exception()
            if error is not None:
                # Nobody awaits this round any more; without this line the
                # failure would leave no trace. There is no receipt text for
                # it, so she is told nothing further.
                logger.error("the first round of a dispatch failed after the early receipt", exc_info=error)
                return
            receipt = task.result()

            async def tell() -> None:
                # Looked at when it is written (a stop of everything may come
                # between this callback and then).
                said = receipt
                if generation != self._dispatch_generation:
                    if receipt.kind != "stop_failed":
                        # Everything was stopped since: what this round came
                        # to is over with it, and nothing of it is told now.
                        return
                    # Not what a stop it made could not end: stopping
                    # everything does not take up what is stopped already.
                    # What it said goes on was stopped with everything, but
                    # for what that could not stop: looked at again (and, not
                    # to be read, taken for stopped).
                    going_on: list[Commission] = []
                    if receipt.left_running:
                        try:
                            now = {
                                item.id
                                for item in await self._ledger.select(lanlan_name=lanlan_name, statuses=ACTIVE_STATUSES)
                            }
                        except asyncio.CancelledError:
                            raise
                        except Exception:  # noqa: BLE001 - not said to go on
                            logger.warning("reading her work under way for a late receipt failed", exc_info=True)
                            now = set()
                        going_on = [item for item in receipt.left_running if item.id in now]
                    said = replace(receipt, left_running=going_on)
                await self._reporter.receipt(
                    lanlan_name,
                    kind=said.kind,
                    text=said.text(lang),
                    commission=said.first,
                    # Not told in time what it did with the work: she says so
                    # now, as a question it may have answered still waits. So
                    # a stop that left some of a project's work going on: the
                    # user is not to take it all for stopped meanwhile.
                    urgent=said.unread or bool(said.left_running),
                )

            self._spawn(tell())

        first.add_done_callback(late)
        return Receipt(kind="received")

    async def _first_round(
        self,
        text: str,
        user_text: str,
        lanlan_name: str,
        conversation_id: str | None,
        lang: str,
        source: str,
        generation: int | None = None,
        source_message_ref: str | None = None,
        *,
        input_mode: str = "",
        raw_user_text: str = "",

    ) -> Receipt:
        if generation is None:
            generation = self._dispatch_generation

        await self.expire_deferred()
        request = await self._request(text, user_text, lanlan_name, lang)
        if raw_user_text and not request.raw_user_text:
            request = replace(request, raw_user_text=raw_user_text)
        triage = await self._decision.triage(request)
        # What was read is acted on as it was read. One that ended while the
        # lists were read is among those under way and those that ended: an
        # answer goes to it as it waited (with that question), and what goes
        # on with one that is over takes it as it ended.
        rows = (
            (*request.active, *request.answerable, *request.recent)
            if triage.kind == "continue"
            else (*request.recent, *request.active, *request.answerable)
        )
        by_id = {commission.id: commission for commission in rows}
        targets = [by_id[target] for target in triage.targets if target in by_id]
        calls = triage.model_calls
        # The commission this sentence goes on with, when it is one that is over.
        earlier = targets[0] if triage.kind == "continue" and targets else None

        if triage.kind == "nothing_active":
            return Receipt(kind="nothing_active", model_calls=calls)
        if triage.kind == "ambiguous":
            return Receipt(
                kind="ambiguous",
                commissions=targets,
                model_calls=calls,
                by_buttons=triage.by_buttons,
                also_new_not_dispatched=triage.also_new_deferred,
            )
        if triage.kind == "duplicate" and targets:
            return Receipt(kind="duplicate", commissions=targets, model_calls=calls, unread=triage.unread)
        if triage.kind == "stop" and targets:
            return await self._execute_stop_triage(
                triage=triage,
                targets=targets,
                by_id=by_id,
                lanlan_name=lanlan_name,
                calls=calls,
            )
        if triage.kind == "answer" and targets:
            target = targets[0]
            is_permission = (target.question() or {}).get("kind") == "permission"
            if is_permission and (
                triage.choice is None
                or ((triage.has_note or triage.also_new) and not request.grounding_user_text.strip())
            ):
                return Receipt(
                    kind="unclear_answer",
                    commissions=[target],
                    model_calls=calls,
                    also_new_not_dispatched=triage.also_new_deferred or bool(triage.also_new),
                )
            # Not when NekoPower was switched off, or everything stopped, while
            # the answer was read (two requests to a model): what it allows
            # would start the work again.
            if not self._is_enabled():
                return Receipt(
                    kind="no_capability",
                    reason="disabled",
                    model_calls=calls,
                    also_new_not_dispatched=triage.also_new_deferred or bool(triage.also_new),
                )
            if generation != self._dispatch_generation:
                return Receipt(
                    kind="no_capability",
                    reason="stopped",
                    model_calls=calls,
                    also_new_not_dispatched=triage.also_new_deferred or bool(triage.also_new),
                )
            # As the answer to the question it was read against: that one
            # may be answered, or gone, by now, with another in its place.
            answer_kwargs: dict[str, Any] = {
                "choice": triage.choice,
                "question_id": (target.question() or {}).get("id"),
            }
            if is_permission:
                answer_kwargs["user_text"] = request.grounding_user_text
                answer_kwargs["has_note"] = triage.has_note
                if triage.split_reason:
                    answer_kwargs["split_reason"] = triage.split_reason
                if triage.also_new:
                    answer_kwargs["also_new"] = triage.also_new
            delivered = await self.answer(target.id, text, **answer_kwargs)
            if not delivered:
                return Receipt(
                    kind="ambiguous",
                    commissions=[target],
                    model_calls=calls,
                    also_new_not_dispatched=triage.also_new_deferred or bool(triage.also_new),
                )
            also_receipt: Receipt | None = None
            also_new_failed = triage.also_new_deferred
            if is_permission and triage.also_new:
                from nekopower.host.task_agents.types import normalize_permission_note

                split_context = SplitTaskContext(
                    split_reason=triage.split_reason,
                    original_user_text=normalize_permission_note(request.grounding_user_text),
                    permission_choice=triage.choice or "",
                )
                try:
                    also_receipt = await self._dispatch_also_new(
                        triage.also_new,
                        lanlan_name=lanlan_name,
                        conversation_id=conversation_id,
                        lang=lang,
                        source=source,
                        generation=generation,
                        source_message_ref=source_message_ref,
                        input_mode=input_mode,
                        base_request=request,
                        split_context=split_context,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - answer already delivered; never lose the answered receipt
                    logger.warning(
                        "dispatching also_new task after answering commission %s failed",
                        target.id,
                        exc_info=True,
                    )
                    also_new_failed = True
                else:
                    calls += also_receipt.model_calls
                    if also_receipt.kind == "nothing_active":
                        also_receipt = None
                        also_new_failed = True
            return Receipt(
                kind="answered",
                commissions=[target],
                model_calls=calls,
                narrowed=triage.narrowed,
                also_receipt=also_receipt,
                also_new_not_dispatched=also_new_failed,
            )
        follow_up = targets[0] if targets and triage.kind in ("tell", "continue") else None
        async def pr_review_refusal() -> Receipt | None:
            if follow_up is None or follow_up.status in ("done", "cancelled"):
                return None
            awaiting_pr = await self._ledger.awaits_project_pr(follow_up.id)

            if awaiting_pr:
                return Receipt(kind="no_capability", commissions=[follow_up], reason="pr_under_review", model_calls=calls)
            return None

        refusal = await pr_review_refusal()
        if refusal is not None:
            return refusal
        new_pr_followup = bool(
            follow_up is not None and follow_up.status == "failed" and not follow_up.pr_auto_allowed
            and has_github_pr_keyword(request.grounding_user_text)
        )
        if new_pr_followup:
            earlier = follow_up
        if triage.kind == "tell" and targets and not new_pr_followup:
            # Not when NekoPower was switched off, or everything stopped, while
            # this round was looking (the reading waits for a model): a stop
            # leaves one that is stuck as it is, and passing this on would
            # start it again.
            if not self._is_enabled():
                return Receipt(kind="no_capability", reason="disabled", model_calls=calls, unread=triage.unread)
            if generation != self._dispatch_generation:
                return Receipt(kind="no_capability", reason="stopped", model_calls=calls, unread=triage.unread)
            delivered = await self.tell(
                targets[0].id, text, still_wanted=lambda: self._switched_on() and generation == self._dispatch_generation
            )
            if delivered:
                return Receipt(kind="told", commissions=targets[:1], model_calls=calls)
            # It could not be passed on; treat the sentence as work of its own.
        if earlier is not None and earlier.status == "failed" and not new_pr_followup:
            # A commission that failed is taken up again as it is, where its
            # session stands, with what the sentence adds: as when it is
            # told so directly. One that was done or stopped stays over and
            # is followed up by a commission of its own (below).
            #
            # Not when NekoPower was switched off, or everything stopped,
            # while this round was looking: it is over, a stop does not end
            # it, and taking it up would start work after the stop.
            if not self._is_enabled():
                return Receipt(kind="no_capability", reason="disabled", model_calls=calls)
            if generation != self._dispatch_generation:
                return Receipt(kind="no_capability", reason="stopped", model_calls=calls)
            # Looked at once more where taking it up waits (for its review
            # to be written down, for its session to be set up): a stop may
            # come during that as well, and so may the switch. What is said
            # of it then is said below, where both are read again.
            # The switch, not ``_is_enabled``: that says no as well once
            # this brain is closed, which a host that shuts down does
            # before it ends its task agents. A start caught by that is
            # ended there, as failed because the host shut down, and can
            # be taken up again; called off here, it would be stopped.
            if await self.tell(
                earlier.id, text, still_wanted=lambda: self._switched_on() and generation == self._dispatch_generation
            ):
                return Receipt(kind="told", commissions=[earlier], model_calls=calls)
            earlier = None
        if triage.kind in ("stop", "answer", "duplicate"):
            # What it referred to is no longer there.
            return Receipt(kind="nothing_active", model_calls=calls)
        if triage.kind == "none":
            return Receipt(
                kind="no_capability", reason=await self._no_capability_reason(), model_calls=calls, unread=triage.unread
            )
        # Delivery may have been refused because a PR started waiting during the attempt.
        refusal = await pr_review_refusal()

        # Read again after the waits above: NekoPower may have been switched
        # off, or everything stopped, while this round was looking.
        if not self._is_enabled():
            return Receipt(kind="no_capability", reason="disabled", model_calls=calls, unread=triage.unread)
        if generation != self._dispatch_generation:
            return Receipt(kind="no_capability", reason="stopped", model_calls=calls, unread=triage.unread)
        if refusal is not None:
            return refusal

        follows: dict[str, Any] = {}
        if earlier is not None:
            # Where it goes on when a task agent takes it: in the session of
            # the commission it follows up, with what was said there, in the
            # same working directory, under the same project. That one
            # stays as it ended. Written down in the second round, which
            # chooses for this sentence as for any other.
            follows = {"continues": earlier.id, "project": earlier.project}
            if not new_pr_followup:
                follows["session_id"] = earlier.session_id
        return await self._file_new_commission(
            text,
            user_text,
            lanlan_name=lanlan_name,
            conversation_id=conversation_id,
            lang=lang,
            source=source,
            source_message_ref=source_message_ref,
            input_mode=input_mode,
            request=request,
            triage=triage,
            calls=calls,
            follows=follows,

        )

    async def _dispatch_also_new(
        self,
        also_text: str,
        *,
        lanlan_name: str,
        conversation_id: str | None,
        lang: str,
        source: str,
        generation: int,
        source_message_ref: str | None,
        input_mode: str,
        base_request: DecisionRequest,
        split_context: SplitTaskContext,
    ) -> Receipt:
        """Dispatch an independent ``also_new`` task split from a permission reply.

        Avoids re-running ``read_under_way`` on the just-answered permission
        while preserving duplicate checks, capability probing, and passing
        ``split_context`` (small-model verdict + verbatim turn utterance) to
        both the big-model plugin selector and any spawned task agent.
        """
        from config.nekopower_settings import DISPATCH_TEXT_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        # Preserve internal repeated spaces (e.g. paths like "/tmp/Q1  report.csv")
        # while keeping dispatch/title text on a single line.
        single_line = " ".join(line.strip() for line in str(also_text or "").splitlines() if line.strip())
        also_dispatch_text = truncate_to_tokens(single_line, DISPATCH_TEXT_MAX_TOKENS)
        if not also_dispatch_text:
            return Receipt(kind="nothing_active")
        if not self._is_enabled():
            return Receipt(kind="no_capability", reason="disabled")
        if generation != self._dispatch_generation:
            return Receipt(kind="no_capability", reason="stopped")
        under_way = await self._ledger.select(lanlan_name=lanlan_name, statuses=ACTIVE_STATUSES)
        live_active = [item for item in under_way if item.parent_id is None]
        best = find_duplicate(also_dispatch_text, also_dispatch_text, live_active)
        if best is not None:
            return Receipt(kind="duplicate", commissions=[best])
        also_request = replace(
            base_request,
            dispatch_text=also_dispatch_text,
            user_text=also_dispatch_text,
            raw_user_text=also_dispatch_text,
            active=live_active,
            answerable=[],
            recent=[],
            preferences="",
            split_context=split_context,
        )
        also_triage = await self._decision.probe(also_request)
        if also_triage.kind == "none":
            return Receipt(
                kind="no_capability",
                reason=await self._no_capability_reason(),
                model_calls=also_triage.model_calls,
            )
        if not self._is_enabled():
            return Receipt(kind="no_capability", reason="disabled", model_calls=also_triage.model_calls)
        if generation != self._dispatch_generation:
            return Receipt(kind="no_capability", reason="stopped", model_calls=also_triage.model_calls)
        return await self._file_new_commission(
            also_dispatch_text,
            also_dispatch_text,
            lanlan_name=lanlan_name,
            conversation_id=conversation_id,
            lang=lang,
            source=source,
            source_message_ref=source_message_ref,
            input_mode=input_mode,
            request=also_request,
            triage=also_triage,
            calls=also_triage.model_calls,
            split_context=split_context,
        )

    async def _file_new_commission(
        self,
        text: str,
        user_text: str,
        *,
        lanlan_name: str,
        conversation_id: str | None,
        lang: str,
        source: str,
        source_message_ref: str | None,
        input_mode: str,
        request: DecisionRequest,
        triage: Triage,
        calls: int,
        follows: dict[str, Any] | None = None,
        split_context: SplitTaskContext | None = None,
    ) -> Receipt:
        if self._disk_gate is not None:
            generation = self._dispatch_generation
            short = await self._disk_gate.refuse(lanlan_name, project=(follows or {}).get("project"))
            if short is not None:
                return Receipt(
                    kind="no_capability", reason=short.reason, reason_words=short.words(),
                    model_calls=calls, unread=triage.unread,
                )
            # Read again after that wait: NekoPower may have been switched off, or everything stopped.
            if not self._is_enabled():
                return Receipt(kind="no_capability", reason="disabled", model_calls=calls, unread=triage.unread)
            if generation != self._dispatch_generation:
                return Receipt(kind="no_capability", reason="stopped", model_calls=calls, unread=triage.unread)

        from config.nekopower_settings import COMMISSION_TITLE_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        if split_context is not None:
            # Auto-PR eligibility must come strictly from verbatim user words for this
            # split clause: never from a small-model paraphrase and never from Target 1.
            single_line_orig = " ".join(
                line.strip() for line in split_context.original_user_text.splitlines() if line.strip()
            )
            pr_allowed = bool(text) and text in single_line_orig and has_github_pr_keyword(text)
        else:
            pr_allowed = has_github_pr_keyword(request.grounding_user_text)

        split_events: list[tuple[str, dict[str, Any]]] = []
        if split_context is not None:
            split_events.append(
                (
                    "also_new_split",
                    {
                        "split_reason": split_context.split_reason,
                        "original_user_text": split_context.original_user_text,
                        "permission_choice": split_context.permission_choice,
                    },
                )
            )
        commission, created = await self._ledger.create(
            unless=lambda active: find_duplicate(
                text, user_text, active,
            ),
            lanlan_name=lanlan_name,
            title=truncate_to_tokens(text, COMMISSION_TITLE_MAX_TOKENS),
            dispatch_text=text,
            user_text=user_text,
            source=source,
            source_message_ref=source_message_ref,
            conversation_id=conversation_id,
            lang=lang,
            pr_auto_allowed=int(pr_allowed),
            events=split_events,
        )
        if not created:
            return Receipt(kind="duplicate", commissions=[commission], model_calls=calls, unread=triage.unread)
        if self._task_agents is not None:
            # What was said just before it, as of now: by the time it is
            # chosen who does it, more may have been said, and what the
            # sentence refers to may no longer be among what is kept.
            self._task_agents.note_filed(commission)
            if str(input_mode or "").strip().lower() in ("audio", "voice"):
                mark_voice = getattr(self._task_agents, "note_voice_dispatch", None)
                if callable(mark_voice):
                    mark_voice(commission.id)
            if split_context is not None:
                note_split = getattr(self._task_agents, "note_also_new_context", None)
                if callable(note_split):
                    note_split(commission.id, split_context)
        request.active = [item for item in request.active if item.id != commission.id]
        self._spawn(self._second_round(commission, request, triage, follows=follows or {}), commission_id=commission.id)
        return Receipt(kind="accepted", commissions=[commission], model_calls=calls, unread=triage.unread)

    async def _execute_stop_triage(
        self,
        *,
        triage: Triage,
        targets: list[Commission],
        by_id: dict[str, Commission],
        lanlan_name: str,
        calls: int,
    ) -> Receipt:
        """Stop every targeted commission and build the resulting stop/ambiguous receipt."""
        # Every one it means: "stop everything on the shop site" may be several.
        # Each is stopped on its own: one that cannot be does not keep the
        # others going. Only what this stop ends is said to be stopped (not
        # one that ended meanwhile or was stopped from the board, nor one
        # that is gone); one it could not stop is said to be so.
        stopped: list[Commission] = []
        # Stopped, though what was running could not all be told to end.
        unconfirmed: list[Commission] = []
        not_stopped: list[Commission] = []
        # Over already (ended meanwhile, or stopped from the board).
        over: list[Commission] = []
        for target in targets:
            if self._closed:
                # Closing ends what is under way with the host; nothing
                # more is begun after it.
                break
            try:
                after, moved, failed = await self._stop(target.id, reason="stopped through a dispatch", notify=False)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the others are stopped all the same
                # Its status was not written: it goes on as it was.
                logger.warning("stopping commission %s through a dispatch failed", target.id, exc_info=True)
                not_stopped.append(target)
                continue
            if failed is not None:
                logger.warning("ending what commission %s was running failed", target.id, exc_info=failed)
            if moved and after is not None:
                (stopped if failed is None else unconfirmed).append(after)
            elif failed is not None and after is not None:
                # Over already, and what it ran could not be told to end
                # again: not said to be nothing.
                unconfirmed.append(after)
            elif after is not None:
                over.append(after)
        # What of their project's work goes on, not meant by the stop ("the
        # footer one" of the shop site's): as it is now, so not one that
        # ended meanwhile or went with the stop. Read at once, in one look
        # at her work under way. Not once the host is closing: it ends
        # all of it.
        left_running: list[Commission] = []
        if triage.left_running and not self._closed:
            try:
                under_way = await self._ledger.select(lanlan_name=lanlan_name, statuses=ACTIVE_STATUSES)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - said as it was read: under way
                logger.warning("reading her work under way after a stop failed", exc_info=True)
                under_way = [by_id[item] for item in triage.left_running if item in by_id]
            now = {item.id: item for item in under_way}
            left_running = [now[item] for item in triage.left_running if item in now]
        if not_stopped or unconfirmed:
            return Receipt(
                kind="stop_failed", commissions=not_stopped, stopped=stopped, unconfirmed=unconfirmed,
                left_running=left_running, model_calls=calls,
            )
        if not stopped:
            if left_running:
                # What it names was over already (with how it ended), while
                # more of its project goes on: that may be what was meant.
                # Which, the user is asked.
                return Receipt(kind="ambiguous", commissions=[*over, *left_running], model_calls=calls)
            return Receipt(kind="nothing_active", model_calls=calls)
        return Receipt(kind="stopped", commissions=stopped, left_running=left_running, model_calls=calls)

    async def _second_round(
        self,
        commission: Commission,
        request: DecisionRequest,
        triage: Triage,
        *,
        follows: dict[str, Any] | None = None,
    ) -> None:
        """Choose who does a commission, and hand it over.

        ``follows`` is where the commission goes on when it adds to one a
        task agent did (the session, the commission, the project). It is
        chosen for like any other: a plugin that is picked does it, and
        what the sentence states for good is kept. Only handed to a task
        agent does it become part of that session; done by a plugin, or by
        nothing, it has no part in it, and holds nothing of it.
        """
        # Whether a task agent has it: what was kept for one goes otherwise.
        handed_over = False
        try:
            if (commission.pr_delivery_requested or commission.pr_auto_allowed) and follows:
                prior_id = follows.get("continues")
                request = replace(
                    request,
                    active=[item for item in request.active if item.id != prior_id or item.status not in ENDED_STATUSES],
                )
            request.preferences = await self._preferences.render(request.match_text)
            selection = await self._decision.select(request, triage)
            if commission.pr_delivery_requested and selection.route != "duplicate":
                # Keep the assessors' preferences and plugin candidates, while ensuring
                # that PR work runs in a task agent rather than through a direct entry.
                available = await self._task_agent_available()
                if not available or selection.route == "plugin":
                    selection = replace(
                        selection,
                        route="task_agent" if available else "none",
                        reason="pr_delivery_requested" if available else "pr_delivery_needs_task_agent",
                        plugin_id=None, entry_id=None, plugin_args=None,
                    )
            repeats = selection.route == "duplicate" and bool(selection.duplicate_of)
            if not self._switched_on() and not repeats:
                # NekoPower was switched off while it was chosen who does
                # it. Nothing new is begun while it is off, by a task
                # agent or by a plugin: a sentence dispatched now would
                # be turned away. And nothing of what was chosen is
                # written down: not the session it would have gone on
                # in, nor what the sentence states for good.
                # (One that repeats something under way begins nothing:
                # it is withdrawn as that, below, which is what there
                # is to tell her of it whatever the switch says. Of
                # that one what was chosen is written down as ever.)
                # (The switch, not ``_is_enabled``: a brain that is being
                # closed hands it over, and the start ends as failed
                # because the host shut down, to be taken up again.)
                await self._overturn_switched_off(commission)
                return
            goes_on = bool(follows) and selection.route == "task_agent" and self._task_agents is not None
            if goes_on:
                values = dict(follows or {})
                project = values.pop("project", None)
                if commission.pr_delivery_requested:
                    # The preceding task may have used a seat that edits project files directly.
                    values.pop("session_id", None)
                if project:
                    # Under the project of the one it goes on with, noted as
                    # such: it was filed with none (``Ledger.file_under_project``).
                    commission = await self._ledger.file_under_project(commission.id, project, **values) or commission
                else:
                    commission = await self._ledger.update(commission.id, **values) or commission
            await self._ledger.append_event(
                commission.id,
                "decision",
                {
                    "route": selection.route,
                    "plugin_id": selection.plugin_id,
                    "entry_id": selection.entry_id,
                    "reason": selection.reason,
                    "model_calls": triage.model_calls + selection.model_calls,
                    # Which commission it goes on with, in that one's session.
                    **({"continues": commission.continues} if goes_on else {}),
                },
            )
            if selection.preference and (
                request.split_context is None or selection.route in ("plugin", "task_agent")
            ):
                # Something she stated for good: it applies from now on. Its
                # kind is read from its words; reporting and ask-first rules
                # then reach every task, not only ones sharing words with it.
                # For a split ``also_new`` task, persist preferences only after
                # round-2 verification accepts the split (never on route="none"
                # or duplicate rejections).
                await self._preferences.state(
                    selection.preference,
                    kind=preference_kind(selection.preference),
                    lanlan_name=commission.lanlan_name,
                    source_commission=commission.id,
                )
            if selection.route == "plugin":
                try:
                    async with call_audit.call(self._ledger, commission.id, "direct", "plugin") as direct:
                        await self._call_plugin(commission, selection, request, direct)
                except call_audit.CommissionEnded:
                    return
                except call_audit.AuditFull as exc:
                    moved = await self._ledger.transition(commission.id, "failed", reason=str(exc))
                    if moved.applied:
                        await self._reporter.correction(commission, reason="no_capability", detail="audit_full", text=str(exc))
            elif selection.route == "task_agent" and self._task_agents is not None:
                # Asked once its session is made ready, before it takes a
                # place: NekoPower may have been switched off meanwhile.
                still_on, turned_away = self._asks_whether_on()
                await self._task_agents.submit(
                    commission, candidate_plugin_ids=selection.shown_plugin_ids, still_wanted=still_on,
                    room_to_work=self._room_to_work,
                )
                # The task agents have it from here on (started, queued, or
                # failed by them, with what was kept for it gone). Before
                # that, a handing over that fails or is cut off leaves it
                # with nobody, and what was kept goes below.
                handed_over = True
                if turned_away:
                    # It took no place, and is nobody's: put down as what
                    # it is, whatever the switch says by now.
                    await self._overturn_switched_off(commission)
            elif repeats:
                await self._overturn_duplicate(commission, selection.duplicate_of)
            else:
                reason = "pr_delivery_needs_task_agent" if selection.reason == "pr_delivery_needs_task_agent" else None
                await self._overturn_no_capability(commission, selection.reason, reason=reason)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the commission fails with the reason
            logger.exception("second round of commission %s failed", commission.id)
            moved = await self._ledger.transition(
                commission.id, "failed", reason=f"internal error: {type(exc).__name__}"
            )
            if moved.applied:
                await self._reporter.correction(
                    commission, reason="no_capability", detail="error", text=self._no_capability_text(commission, "no_match")
                )
        finally:
            if not handed_over and self._task_agents is not None:
                self._task_agents.drop_excerpt(commission.id)

    def _asks_whether_on(self) -> tuple[Callable[[], bool], list[bool]]:
        """Return what says whether NekoPower is switched on, and a list that is filled once it said no.

        For whoever is handed a commission and waits for something
        before it begins: asked there, last thing, a commission that
        is turned away is put down by what was said then, and not
        by what the switch says a moment later.
        """
        turned_away: list[bool] = []

        def still_on() -> bool:
            on = self._switched_on()
            if not on:
                turned_away.append(True)
            return on

        return still_on, turned_away

    def _no_capability_text(self, commission: Commission, reason: str, words: dict[str, str] | None = None) -> str:
        return Receipt(
            kind="no_capability", commissions=[commission], reason=reason, reason_words=words or {}
        ).text(commission.lang or "en")

    async def _overturn_no_capability(
        self, commission: Commission, why: str, *, reason: str | None = None, words: dict[str, str] | None = None
    ) -> None:
        """Accepted, yet nothing can do it: fail the commission and tell her.

        ``reason`` is what she is told when that is known already
        (``disabled``: NekoPower was switched off before anything had
        the commission); else it is looked up. ``words`` is what the words
        of that reason are filled with.
        """
        reason = reason or await self._no_capability_reason()
        moved = await self._ledger.transition(
            commission.id, "failed", reason=f"nothing can do this: {why or reason}"
        )
        if moved.applied:
            await self._reporter.correction(
                commission, reason="no_capability", detail=reason,
                text=self._no_capability_text(commission, reason, words),
            )

    async def _overturn_switched_off(self, commission: Commission) -> None:
        """Accepted, and NekoPower was switched off before anything had begun it: fail the commission and tell her so."""
        await self._overturn_no_capability(commission, "NekoPower was switched off meanwhile", reason="disabled")

    async def _overturn_duplicate(self, commission: Commission, duplicate_of: str) -> None:
        """Accepted, yet it repeats something under way: withdraw it and tell her."""
        original = await self._ledger.get(duplicate_of)
        moved = await self._ledger.transition(commission.id, "cancelled", reason=f"repeats commission {duplicate_of}")
        if moved.applied:
            text = ""
            if original is not None:
                text = Receipt(kind="duplicate", commissions=[original]).text(commission.lang or "en")
            await self._reporter.correction(commission, reason="duplicate", detail=duplicate_of, text=text)

    # -- the direct route -------------------------------------------------

    async def _mcp_forbidden(self, selection: Selection, request: DecisionRequest) -> bool:
        """Whether the chosen entry reaches an MCP server forbidden by now."""
        _plugin, entry = find_entry(request.plugins, str(selection.plugin_id), selection.entry_id)
        if entry is None:
            return False
        return mcp_entry_forbidden(str(selection.plugin_id), entry, await self._denied_mcp())

    async def _call_plugin(
        self, commission: Commission, selection: Selection, request: DecisionRequest, direct: call_audit.Call
    ) -> None:
        """Call the chosen plugin entry and turn its result into the commission's end."""
        if await self._permission_store.mode("plugin_entry") == "deny" or await self._mcp_forbidden(selection, request):
            # Forbidden while the model was choosing: nothing is called.
            direct.status, direct.reason = "denied", "settings"
            await self._overturn_no_capability(commission, "denied")
            return
        moved = await self._ledger.transition(
            commission.id,
            "working",
            reason="calling a plugin entry",
            route="plugin",
            plugin_id=selection.plugin_id,
            entry_id=selection.entry_id,
        )
        if not moved.applied:
            direct.status = "cancelled"
            return
        _plugin, entry = find_entry(request.plugins, str(selection.plugin_id), selection.entry_id)

        async def run_created(run_id: str) -> None:
            await self._ledger.append_event(
                commission.id,
                "plugin_run",
                {"run_id": run_id, "plugin_id": selection.plugin_id, "entry_id": selection.entry_id, "via": "direct"},
            )

        async def progress(**update: Any) -> None:
            await self._ledger.append_event(commission.id, "progress", update)
            if self._on_progress is not None:
                try:
                    self._on_progress(commission, update)
                except Exception:  # noqa: BLE001 - showing progress must not disturb the call
                    logger.debug("a progress listener failed", exc_info=True)

        # Asked as the task that sends the request for the run begins:
        # what was written down of the choice, the permissions and the
        # list of plugins are waited for since NekoPower was seen to be
        # on, and it may have been switched off meanwhile.
        still_on, turned_away = self._asks_whether_on()
        capability = next(
            (item for item in capabilities_of_plugin(_plugin or {}) if item.entry_id == selection.entry_id), None
        )
        if capability is None or not capability.available:
            direct.status, direct.reason = "denied", "settings"
            await self._overturn_no_capability(commission, "unverified plugin capability", reason="denied")
            return
        with ExitStack() as cleanup:
            grants = []
            scope = GrantScope(capability.kind, capability.id)
            checks = [("plugin_entry", None)]
            if capability.permission != "plugin_entry":
                checks.append((capability.permission, capability.permission_key))
            for category, key in checks:
                decision = await self._permissions.check(
                    commission.id, category, key=key, scope=scope, hold_once=True,
                    detail={"tool": capability.tool_name, "title": capability.title, "capability": capability.id},
                )
                if not decision.allow or not decision.grant_id:
                    direct.status = "denied"
                    direct.reason = "user" if decision.reason == DENIED_BY_USER else "settings"
                    await self._overturn_no_capability(commission, "permission refused", reason="denied")
                    return
                grants.append(decision.grant_id)
                cleanup.callback(self._permissions.release_grant, decision.grant_id)
            direct.grant_id = self._permissions.authorization_ref(grants[-1])
            stopped_for = ""

            def still_wanted() -> bool:
                nonlocal stopped_for
                if not still_on():
                    return False
                if not self._registry.plugins_enabled():
                    stopped_for = "not_enabled"
                elif not all(self._permissions.grant_active(ref) for ref in grants):
                    stopped_for = "denied"
                return not stopped_for

            outcome = await audited_run_entry(
                self._ledger, self._runner, commission_id=commission.id,
                plugin_id=selection.plugin_id,
                entry_id=selection.entry_id,
                args=selection.plugin_args,
                lanlan_name=commission.lanlan_name,
                conversation_id=commission.conversation_id,
                latest_user_request=commission.user_text,
                on_progress=progress,
                on_run_created=run_created,
                matches_entry=capability.matches_entry,
                still_wanted=still_wanted,
            )
        direct.status = plugin_terminal_status(outcome.success, outcome.data)
        if turned_away:
            direct.status = "cancelled"
            # Nothing was called: put down as what it is, and not as a
            # call that failed.
            await self._overturn_switched_off(commission)
            return
        if outcome.reason == "entry_changed":
            stopped_for = "denied"
        if stopped_for:
            direct.status, direct.reason = "denied", "settings"
            await self._overturn_no_capability(commission, "plugin unavailable before submission", reason=stopped_for)
            return
        await self._finish_direct(commission, request.plugins, entry, outcome)

    async def _finish_direct(
        self,
        commission: Commission,
        plugins: list[dict[str, Any]],
        entry: dict[str, Any] | None,
        outcome: RunOutcome,
    ) -> None:
        from config.nekopower_settings import DEFERRED_COMMISSION_SECONDS, TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        detail = describe_result(entry, outcome, lang=commission.lang)
        terminal = plugin_terminal_status(outcome.success, outcome.data)
        result_kind, expires_in_s = resolve_result_contract(entry, outcome.envelope)
        delivery = resolve_delivery_mode(outcome.envelope)
        plugin = next((item for item in plugins if item.get("id") == outcome.plugin_id), None)
        source_name = str((plugin or {}).get("name") or outcome.plugin_id)

        if outcome.success and isinstance(outcome.data, dict) and outcome.data.get("deferred") is True:
            # The plugin finishes this later and calls back; until then the
            # commission stays open and nothing is reported.
            deadline = self._ledger._clock() + DEFERRED_COMMISSION_SECONDS
            # Keep how the plugin wants it reported, so a timeout reported
            # later is as quiet as the result would have been.
            await self._ledger.update(
                commission.id, deferred_until=deadline, delivery=commission.delivery or delivery
            )
            reminder_id = outcome.data.get("reminder_id")
            await self._ledger.append_event(commission.id, "deferred", {"reminder_id": reminder_id})
            self._arm_deferred(commission.id, DEFERRED_COMMISSION_SECONDS)
            if reminder_id:
                # Tracked as the commission's work, so a stop meanwhile cancels it.
                self._spawn(
                    self._bind_deferred(commission, outcome.plugin_id, str(reminder_id)), commission_id=commission.id
                )
            return

        completed = terminal == "completed"
        failed_text = (detail or str(outcome.error or "")).strip()
        summary = detail if outcome.success else failed_text
        if outcome.success:
            report = self._reporter.task_result_report(
                commission,
                channel=CHANNEL_PLUGIN,
                success=completed,
                summary=detail,
                detail=detail,
                status="completed" if completed else terminal,
                source_kind="plugin",
                source_name=source_name,
                delivery_mode=delivery,
                # Only a completed result keeps its own kind and expiry.
                result_kind=result_kind if completed else "task_result",
                expires_in_s=expires_in_s if completed else None,
            )
        else:
            report = self._reporter.task_result_report(
                commission,
                channel=CHANNEL_PLUGIN,
                success=False,
                summary=failed_text,
                detail=failed_text,
                error_message=failed_text,
                status="failed",
                source_kind="plugin",
                source_name=source_name,
                delivery_mode=delivery,
            )
        # The status and the report are stored together. When the commission
        # was stopped while the plugin was at work, the stop stands and
        # nothing is reported.
        await self._reporter.transition(
            commission.id,
            _DIRECT_STATUS[terminal],
            reason=outcome.reason or terminal,
            report=report,
            result_summary=truncate_to_tokens(summary, TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS),
        )

    async def _bind_deferred(self, commission: Commission, plugin_id: str, reminder_id: str) -> None:
        """Tell the plugin which commission its deferred work belongs to."""
        current = await self._ledger.get(commission.id)
        if current is None or current.status != "working":
            # Stopped or ended before the plugin was told: it is not called.
            return
        try:
            outcome = await audited_run_entry(
                self._ledger, self._runner, commission_id=commission.id,
                plugin_id=plugin_id,
                entry_id=BIND_TASK_ENTRY,
                args={"reminder_id": reminder_id, "agent_task_id": commission.id},
                # Not chosen by a model: a plugin may well hide this entry from
                # selection, and it has to be reachable all the same.
                housekeeping=True,
            )
        except (call_audit.AuditFull, call_audit.CommissionEnded) as exc:
            logger.warning("deferred binding skipped for commission %s (%s)", commission.id, type(exc).__name__)
            return
        if not outcome.success:
            logger.warning("binding deferred work of commission %s failed: %s", commission.id, outcome.error)

    def _arm_deferred(self, commission_id: str, delay: float) -> None:
        loop = asyncio.get_running_loop()

        def fire() -> None:
            # A fired timer is dropped first: when the loop's clock runs a
            # little ahead of the ledger's, the sweep finds the deadline not
            # yet passed and sets a new timer for what is left.
            if self._deferred_timers.get(commission_id) is timer:
                del self._deferred_timers[commission_id]
            self._spawn(self.expire_deferred())

        timer = loop.call_later(max(delay, 0.0), fire)
        previous = self._deferred_timers.pop(commission_id, None)
        if previous is not None:
            previous.cancel()
        self._deferred_timers[commission_id] = timer

    async def expire_deferred(self) -> int:
        """Fail deferred commissions whose callback never came. Returns how many.

        Each one is reported once, the way a failed plugin call is.
        """
        reason = "Deferred task timeout (callback not received)"
        now = self._ledger._clock()
        expired = 0
        for commission in await self._ledger.select(statuses={"working"}):
            if commission.deferred_until is None:
                continue
            if commission.deferred_until > now:
                if commission.id not in self._deferred_timers:
                    # Kept over a restart of the host: its timer went with
                    # the old process, so it is set again for what is left.
                    self._arm_deferred(commission.id, commission.deferred_until - now)
                continue
            report = self._reporter.task_result_report(
                commission,
                channel=CHANNEL_PLUGIN,
                success=False,
                summary=reason,
                detail=reason,
                error_message=reason,
                status="failed",
                source_kind="plugin",
                source_name=str(commission.plugin_id or commission.title),
                delivery_mode=commission.delivery or "proactive",
            )
            moved = await self._reporter.transition(
                commission.id, "failed", reason=reason, report=report, deferred_until=None
            )
            if not moved.applied:
                continue
            expired += 1
            timer = self._deferred_timers.pop(commission.id, None)
            if timer is not None:
                timer.cancel()
        return expired

    async def complete_deferred(self, commission_id: str) -> bool:
        """Mark a deferred commission done; called when the plugin's callback arrives."""
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.deferred_until is None or commission.status != "working":
            return False
        if commission.deferred_until <= self._ledger._clock():
            # Too late, though no sweep has failed it yet (after a restart,
            # before the host's first use): it times out, as it would have.
            await self.expire_deferred()
            return False
        moved = await self._ledger.transition(
            commission_id, "done", reason="deferred callback completed", deferred_until=None
        )
        timer = self._deferred_timers.pop(commission_id, None)
        if timer is not None:
            timer.cancel()
        return moved.applied

    # -- acting on an existing commission ---------------------------------

    async def abort(
        self, commission_id: str, *, reason: str = "stopped", notify: bool = True, all_told: bool = False,
        run: int | None = None, unless_told_since: tuple[int, Collection[str]] | None = None,
    ) -> Commission | None:
        """Stop a commission. Returns it as it is afterwards, or None if unknown.

        The status is set first, so nothing that is still running can change
        it afterwards. Then the running parts are told: a plugin run is
        cancelled on the plugin server, a task agent is closed. ``notify`` is
        False when she asked for the stop herself and the receipt tells her.

        The status and what follows it run as one task of their own: a caller
        that goes away once the status is written does not leave the plugin
        run or the task agent going. A commission that was over already is
        left as it was, but for what may still be going of it
        (``_end_what_is_left``): stopping it again is how what failed to end
        at its stop is tried again.

        ``all_told``: a cancel the plugin server did not take is raised as
        well, for a caller that says whether the work was stopped (the
        agency); else it is passed over, as before.

        ``run``: the run of the commission that is meant (``Ledger.run_of``).
        Where that is not its run as the stop is written, one that ended and
        was taken up again since, nothing is written or ended, and
        ``NotThisRun`` is raised. ``unless_told_since``: what the user knew of
        it as they took it back (``Ledger.transition``). Told more than that,
        it is left alone as well, and ``ToldMoreSince`` is raised.
        """
        after, _moved, failed = await self._stop(
            commission_id, reason=reason, notify=notify, run=run, unless_told_since=unless_told_since
        )
        # (A cancel the plugin server did not take is asked again by the next
        # stop, as before; the board shows the status as it is.)
        if failed is not None and (all_told or not isinstance(failed, _CancelNotTaken)):
            raise failed
        return after

    async def _stop(
        self, commission_id: str, *, reason: str, notify: bool, run: int | None = None, unless_told_since: tuple[int, Collection[str]] | None = None
    ) -> tuple[Commission | None, bool, Exception | None]:
        """``abort``, whether this call is what stopped it (not one that was over already), and what failed after its status was written."""
        caller = asyncio.current_task()
        stopping = asyncio.ensure_future(self._abort(
            commission_id, reason=reason, notify=notify, caller=caller, run=run, unless_told_since=unless_told_since
        ))
        self._stopping.add(stopping)
        stopping.add_done_callback(self._stopping.discard)
        return await asyncio.shield(stopping)

    async def _abort(
        self, commission_id: str, *, reason: str, notify: bool, caller: asyncio.Task[Any] | None, run: int | None,
        unless_told_since: tuple[int, Collection[str]] | None = None,
    ) -> tuple[Commission | None, bool, Exception | None]:
        commission = await self._ledger.get(commission_id)
        if commission is None:
            return None, False, None
        report = None
        if notify:
            report = self._reporter.task_result_report(
                commission,
                channel=CHANNEL_PLUGIN if commission.route == "plugin" else "task_agent",
                success=False,
                summary=reason,
                detail=reason,
                error_message=reason,
                status="cancelled",
                source_kind=commission.route or "",
                source_name=commission.title,
                delivery_mode=commission.delivery or "proactive",
            )
        # The stop and its report are stored together.
        moved = await self._reporter.transition(
            commission_id, "cancelled", reason=reason, report=report, deferred_until=None, only_run=run,
            unless_told_since=unless_told_since,
        )
        if not moved.applied:
            # As it is now, not as it was read before the stop was asked for.
            ended = moved.commission or commission
            if moved.refusal == ANOTHER_RUN_REFUSAL:
                # What may still be going is the later run's: none of it is touched.
                return ended, False, NotThisRun(moved.refusal)
            if moved.refusal == TOLD_SINCE_REFUSAL:
                return ended, False, ToldMoreSince(moved.refusal)
            return ended, False, await self._end_what_is_left(ended, reason)
        timer = self._deferred_timers.pop(commission_id, None)
        if timer is not None:
            timer.cancel()
        # What runs is told to end, each part on its own: one that fails does
        # not leave the others going. The first failure is handed back with
        # the commission, stopped all the same (its status is written).
        failed: Exception | None = None
        try:
            await self._runner.cancel_commission(commission_id, reason)
        except Exception as exc:  # noqa: BLE001 - the task agent is closed all the same
            failed = exc
        else:
            if self._runner.cancels_not_taken(commission_id):
                # Asked, and not taken (no connection, an error answer): the run may go on.
                failed = _CancelNotTaken("the plugin server did not take the cancel of every run")
        work = self._work.get(commission_id)
        if work is not None and work is not caller:
            work.cancel()
        if self._task_agents is not None:
            try:
                await self._task_agents.abort(commission_id)
            except Exception as exc:  # noqa: BLE001 - handed back, as the one above
                # Before a cancel not taken, which the board passes over: a
                # task agent left open is said.
                failed = exc if failed is None or isinstance(failed, _CancelNotTaken) else failed
        target = (
            # Without an entry id the plugin alone names it, not "<plugin>.None".
            (f"{commission.plugin_id}.{commission.entry_id}" if commission.entry_id else str(commission.plugin_id))
            if commission.route == "plugin" and commission.plugin_id
            else (commission.route or "")
        )
        if commission.route == "plugin" and commission.plugin_id and commission.parent_id is None:
            # Being stopped hints at how such things should not be done.
            try:
                await self._preferences.observe(
                    describe_stop(commission.title, target),
                    kind="capability",
                    lanlan_name=commission.lanlan_name,
                    source_commission=commission.id,
                    same_tendency_prefix=stop_tendency_prefix(target),
                )
            except Exception:  # noqa: BLE001 - a hint, and nothing of the stop
                logger.warning("noting the stop of commission %s as a preference failed", commission_id, exc_info=True)
        return moved.commission, True, failed

    async def _end_what_is_left(self, commission: Commission, reason: str) -> Exception | None:
        """For a stop of a commission that was over already: end what may still be going of it.

        A plugin run whose cancel did not get through, whatever ended the
        commission, is asked to cancel again. A stopped commission's task
        agent, whose closing may have failed at that stop, is closed again
        (closing one that is closed already does nothing). One that ended
        any other way keeps its task agent's session as it is. Each part is
        tried on its own, as at the stop itself; what failed is returned.
        """
        failed: Exception | None = None
        if self._runner.active_runs(commission.id):
            try:
                await self._runner.cancel_commission(commission.id, reason)
            except Exception as exc:  # noqa: BLE001 - handed back to the caller
                failed = exc
            else:
                if self._runner.cancels_not_taken(commission.id):
                    failed = _CancelNotTaken("the plugin server did not take the cancel of every run")
        if commission.status == "cancelled" and self._task_agents is not None:
            try:
                await self._task_agents.abort(commission.id)
            except Exception as exc:  # noqa: BLE001 - handed back, as the one above
                failed = exc if failed is None or isinstance(failed, _CancelNotTaken) else failed
        return failed

    async def tell(
        self, commission_id: str, text: str, *, still_wanted: Callable[[], bool] | None = None, **seen: Any
    ) -> bool:
        """Pass a sentence on to a commission. Only a task agent can take one.

        ``still_wanted`` is asked before a commission that is over is taken
        up again with it, after whatever that had to wait for, up to where
        it is given its work. ``seen_question`` is passed on as it is
        (``SteeringMixin.tell``).
        """
        if self._task_agents is None:
            return False
        return await self._task_agents.tell(commission_id, text, still_wanted=still_wanted, **seen)

    async def answer(
        self,
        commission_id: str,
        text: str,
        *,
        choice: str | None = None,
        question_id: str | None = None,
        selected: dict[str, list[str]] | None = None,
        has_note: bool = False,
        user_text: str | None = None,
        split_reason: str = "",
        also_new: str = "",
    ) -> bool:
        """Give the user's answer to a commission that waits for one.

        ``question_id`` says which question it answers (the ``id`` of
        what the commission asked): turned away when another one waits
        by now. Not said, it is for whichever waits.
        """
        if self._task_agents is None:
            return False
        kwargs: dict[str, Any] = {"question_id": question_id, "selected": selected}
        if has_note:
            kwargs["has_note"] = True
        if user_text is not None:
            kwargs["user_text"] = user_text
        if split_reason:
            kwargs["split_reason"] = split_reason
        if also_new:
            kwargs["also_new"] = also_new
        return await self._task_agents.answer(commission_id, text, choice, **kwargs)

    # -- query ------------------------------------------------------------

    async def query(
        self,
        text: str,
        *,
        lanlan_name: str,
        lang: str = "en",
        commission_id: str = "",
    ) -> QueryAnswer:
        """Answer what is going on, inspect one task by short id, or check whether something can be done.

        No model is asked either way. Progress comes from the ledger alone.
        Whether something can be done is judged by the first round's local
        matching, so the answer agrees with the receipt a dispatch would get;
        nothing is filed and nothing runs. In the one case where a dispatch
        would let the small model look (nothing matches locally and no
        task agent can be started) the answer is left open: ``can_do`` is None.
        """
        from config.nekopower_settings import (
            MILESTONE_MAX_TOKENS,
            QUERY_LEDGER_ROWS,
            QUERY_PROGRESS_MAX_TOKENS,
            QUERY_RESULT_MAX_TOKENS,
            QUERY_ROW_MAX_TOKENS,
        )
        from config.prompts.prompts_nekopower_brain import NO_CAPABILITY_REASONS, QUERY_TEXTS
        from nekopower.host.reports import tokens_text
        from utils.tokenize import count_tokens, truncate_to_tokens

        lang = prompt_language(lang)
        words = _texts(QUERY_TEXTS, lang)
        text = " ".join(str(text or "").split())
        target_id = str(commission_id or "").strip()
        await self.expire_deferred()

        now = self._ledger._clock()
        if target_id:
            return await self._query_by_id(target_id, lanlan_name=lanlan_name, lang=lang, words=words, now=now)

        if text and is_capability_question(text):
            reason_words: dict[str, str] = {}
            if not self._is_enabled():
                reason = "disabled"
                can_do, calls, names = False, 0, []
            elif (short := await self._disk_shortage()) is not None:
                # As a dispatch would be answered now.
                reason, reason_words = short.reason, short.words()
                can_do, calls, names = False, 0, []
            else:
                request = await self._request(text, "", lanlan_name, lang)
                # Local matching only: a query never asks a model.
                triage = await self._decision.probe(request, ask_model=False)
                calls = triage.model_calls
                names = triage.candidate_ids
                if triage.kind == "unsure":
                    # A dispatch would let the small model look before saying
                    # no; a query does not, so it draws no conclusion.
                    can_do, reason = None, ""
                else:
                    can_do = triage.kind != "none"
                    reason = "" if can_do else await self._no_capability_reason()
            if can_do is None:
                answer = words["unsure"]
            elif not can_do:
                why = _texts(NO_CAPABILITY_REASONS, lang).get(reason) or reason
                answer = words["cannot"].format(reason=why.format(**reason_words) if reason_words else why)
            elif names:
                answer = words["can_plugin"].format(names=", ".join(names[:5]))
            else:
                answer = words["can_task_agent"]
            return QueryAnswer(
                text=truncate_to_tokens(answer, QUERY_RESULT_MAX_TOKENS), can_do=can_do, reason=reason, model_calls=calls
            )

        active, recent = await self._visible_query_commissions(lanlan_name=lanlan_name, now=now)
        full_visible = [*active, *recent]
        if text:
            # Which one is meant: the commissions sharing most words with the question first.
            def relevance(commission: Commission) -> float:
                return similarity(text, f"{commission_text(commission)} {commission.result_summary or ''}")

            if any(relevance(item) > 0 for item in (*active, *recent)):
                active = sorted(active, key=relevance, reverse=True)
                recent = sorted(recent, key=relevance, reverse=True)
        total_available = len(active) + len(recent)
        active = active[:QUERY_LEDGER_ROWS]
        recent = recent[: QUERY_LEDGER_ROWS - len(active)]
        # Each row from one look at its commission: its status, what it
        # asks and what it waits for are read together, so that a row does
        # not say "waiting for you" of one that was answered and rests.
        looked = [await self._waiting_words(item, lang) for item in active]
        # Sorted by how each stands as of that look. One that ended since
        # the lists were read is among those that ended, and counts there
        # as one she was told of.
        ended = [seen for seen, _said in looked if seen.status not in ACTIVE_STATUSES]
        active = [seen for seen, _said in looked if seen.status in ACTIVE_STATUSES]
        waiting = {seen.id: said for seen, said in looked if seen.status in ACTIVE_STATUSES}
        # Where the work on each is at, as the HUD card shows it. Not read for one whose
        # line is what it asks the user (``waiting_row``): the question, and the answers on
        # offer at its end, take that line; the detail view by its id tells both.
        def asks(commission: Commission) -> bool:
            if commission.status != "waiting_user":
                return False
            question = commission.question() or {}
            return question.get("kind") == "permission" or bool(pending_question_text(commission, lang))

        at = {item.id: await self._where_it_is_at(item) for item in active if not asks(item)}
        recent = [*ended, *recent]
        listed = [*active, *recent]
        list_truncated = total_available > len(listed)
        # Disambiguate each shown ID against the full visibility window so any
        # listed short ID resolves uniquely in ``_query_by_id`` (O(k * N) = O(N)).
        short_ids = {item.id: _short_id_for(item.id, full_visible) for item in listed}

        def render_list(*, with_ids: bool) -> tuple[list[str], set[str], bool]:
            any_row_truncated = False

            def line(commission: Commission) -> str:
                nonlocal any_row_truncated
                stands = status_word(commission.status, lang)
                if commission.tokens > 0:
                    # What it used so far, its task agents' requests counted in:
                    # she can say what a task cost when she is asked.
                    stands = f"{stands} · {words['used'].format(tokens=tokens_text(commission.tokens))}"
                id_prefix = f"[{short_ids[commission.id]}] " if with_ids else ""
                head = bare = f"- {id_prefix}{commission.title} ({stands})"
                if waiting.get(commission.id):
                    # What it waits for by its own asking, and what waits for it:
                    # right after its status, where a cut does not reach it.
                    head += f" [{waiting[commission.id]}]"
                parts = [head]
                if commission.status == "waiting_user":
                    # What it asks is told whole before what it waits for
                    # besides: where the two do not fit in the row together,
                    # the note of what waits gives way, and not the end of the
                    # question, which is where the answers on offer are.
                    asking = waiting_row(bare, commission, words["asked"], lang)
                    noted = waiting_row(head, commission, words["asked"], lang) if head != bare else asking
                    if asking:
                        chosen = noted if noted.endswith(asking[len(bare) :]) else asking
                        full_question = pending_question_text(commission, lang)
                        if full_question and not chosen.endswith(f" {words['asked'].format(question=full_question)}"):
                            any_row_truncated = True
                        return chosen
                doing, milestone = at.get(commission.id, ("", ""))
                if doing:
                    parts.append(words["doing"].format(doing=doing))
                if milestone:
                    parts.append(words["milestone"].format(summary=truncate_to_tokens(milestone, MILESTONE_MAX_TOKENS)))
                if commission.result_summary:
                    parts.append(words["result"].format(summary=commission.result_summary))
                elif commission.status_reason and commission.status in ("failed", "blocked"):
                    parts.append(words["result"].format(summary=commission.status_reason))
                raw_line = " ".join(parts)
                capped = truncate_to_tokens(
                    raw_line, QUERY_ROW_MAX_TOKENS + (QUERY_PROGRESS_MAX_TOKENS if doing or milestone else 0)
                )
                if capped != raw_line:
                    any_row_truncated = True
                return capped

            built: list[str] = []
            done_set: set[str] = set()
            if active:
                built.append(words["active"])
                built.extend(line(item) for item in active)
            if recent:
                built.append(words["recent"])
                for item in recent:
                    built.append(line(item))
                    if item.status == "done":
                        done_set.add(built[-1])
            return built, done_set, any_row_truncated

        show_ids = len(listed) > 1 or list_truncated
        raw_lines, done_lines, row_truncated = render_list(with_ids=show_ids)
        if not raw_lines:
            # A question that finds no task at all is often one she should
            # have dispatched ("look up the weather"): the answer says what a
            # query is for, so she does not take "no record" for "there is none".
            fitted = [words["empty_asked"] if text else words["empty"]]
        else:
            # Whole lines only. The cut that follows is a backstop and takes
            # nothing once the lines were made to fit.
            fitted = whole_lines_within(raw_lines, QUERY_RESULT_MAX_TOKENS, words["more"])
            whole_truncated = fitted != raw_lines or count_tokens("\n".join(fitted)) > QUERY_RESULT_MAX_TOKENS
            if not show_ids and (row_truncated or whole_truncated):
                # Single item, but truncated: include its short ID so she can
                # look up the full untruncated detail via ``query_tasks(id=...)``.
                raw_lines, done_lines, _ = render_list(with_ids=True)
                fitted = whole_lines_within(raw_lines, QUERY_RESULT_MAX_TOKENS, words["more"])
        # Only a done task the answer still shows once cut to size.
        if done_lines.intersection(fitted):
            self._status_answered_at[lanlan_name] = now
        else:
            self._status_answered_at.pop(lanlan_name, None)
        return QueryAnswer(
            text=truncate_to_tokens("\n".join(fitted), QUERY_RESULT_MAX_TOKENS),
            commissions=listed,
        )

    async def _where_it_is_at(self, commission: Commission) -> tuple[str, str]:
        """Return what a commission's task agent is doing right now and the latest milestone it reported; empty for none.

        As the HUD card shows them, read from the ledger: no model is
        asked. What it is doing only while it is worked on (not while it
        rests, waits for its turn or for the user); the milestone while the
        commission is under way, as the card shows it: not while it is stuck,
        when what it is stuck on is told instead. A plugin called directly
        has neither.
        """
        if commission.route != "task_agent" or commission.status not in UNDER_WAY_STATUSES:
            return "", ""
        from nekopower.host.commission_archive import extract_doing_step

        doing = ""
        try:
            if commission.status == "working" and not commission.resting:
                # Told to her model: the last call without what may carry a secret.
                doing = extract_doing_step(
                    commission, await self._ledger.latest_tool_calls(commission.id), for_a_model=True
                )
            milestone = await self._ledger.latest_milestone(commission.id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the answer goes on without it
            logger.debug("reading where commission %s is at failed", commission.id, exc_info=True)
            return "", ""
        return doing, milestone

    async def _visible_query_commissions(
        self,
        *,
        lanlan_name: str,
        now: float,
    ) -> tuple[list[Commission], list[Commission]]:
        """Return ``(active, recent)`` top-level commissions within the query visibility window."""
        from config.nekopower_settings import QUERY_LEDGER_ROWS, QUERY_RECENT_SECONDS

        active = await self._ledger.select(lanlan_name=lanlan_name, statuses=ACTIVE_STATUSES)
        recent = await self._ledger.select(
            lanlan_name=lanlan_name,
            statuses=ENDED_STATUSES - {"blocked"},
            updated_since=now - QUERY_RECENT_SECONDS,
            limit=max(512, QUERY_LEDGER_ROWS * 32),
        )
        # Task agents started by task agents are their parents' business.
        active = [item for item in active if item.parent_id is None]
        recent = [item for item in recent if item.parent_id is None]
        # One that is in both lists ended between the two readings. It is
        # listed once: one that is looked at again below, as that look
        # finds it (what the second list has of it is of an earlier moment
        # by then: ended there, it may be under way again); any other (one
        # that a plugin carries out is not looked at again), as the second
        # list has it, which is the later of the two readings. Sorted out
        # here, before the lists are cut to size: cut first, a first list
        # that fills the rows by itself would leave no room for what the
        # second has of it, and the earlier reading would be the one told.
        twice = {item.id for item in active}.intersection(item.id for item in recent)
        again = {item.id for item in active if item.id in twice and self._looked_at_again(item)}
        active = [item for item in active if item.id not in twice or item.id in again]
        recent = [item for item in recent if item.id not in again]
        return active, recent

    async def _query_by_id(
        self,
        target_id: str,
        *,
        lanlan_name: str,
        lang: str,
        words: dict[str, str],
        now: float,
    ) -> QueryAnswer:
        """Inspect one visible non-child commission by exact ID or >=6-char unambiguous prefix."""
        from config.nekopower_settings import (
            QUERY_DETAIL_MAX_TOKENS,
            QUERY_DETAIL_MILESTONE_MAX_TOKENS,
            QUERY_DETAIL_REQUEST_MAX_TOKENS,
            QUERY_DETAIL_RESULT_MAX_TOKENS,
            QUERY_LEDGER_ROWS,
            QUERY_RESULT_MAX_TOKENS,
            QUERY_ROW_MAX_TOKENS,
        )
        from nekopower.host.reports import tokens_text
        from utils.tokenize import truncate_to_tokens

        active, recent = await self._visible_query_commissions(lanlan_name=lanlan_name, now=now)
        own = [*active, *recent]
        needle = target_id.casefold()
        exact = [item for item in own if item.id.casefold() == needle]
        if exact:
            matches = exact
        elif len(needle) < _MIN_SHORT_ID_LEN:
            matches = []
        else:
            matches = [item for item in own if item.id.casefold().startswith(needle)]
        if not matches:
            self._status_answered_at.pop(lanlan_name, None)
            return QueryAnswer(
                text=truncate_to_tokens(words["id_not_found"].format(id=target_id), QUERY_DETAIL_MAX_TOKENS),
                commissions=[],
            )
        if len(matches) > 1:
            self._status_answered_at.pop(lanlan_name, None)
            shorts = _short_ids(matches, min_len=max(_MIN_SHORT_ID_LEN, len(target_id) + 1))
            shown = matches[:QUERY_LEDGER_ROWS]
            row_lines = [
                truncate_to_tokens(
                    f"- [{shorts[item.id]}] {item.title} ({status_word(item.status, lang)})",
                    QUERY_ROW_MAX_TOKENS,
                )
                for item in shown
            ]
            lines = [words["id_ambiguous"].format(id=target_id), *row_lines]
            fitted = whole_lines_within(
                lines,
                QUERY_RESULT_MAX_TOKENS,
                words["more"],
                extra_omitted=len(matches) - len(shown),
            )
            kept_rows = 0
            for line in fitted:
                if kept_rows < len(row_lines) and line == row_lines[kept_rows]:
                    kept_rows += 1
            return QueryAnswer(
                text=truncate_to_tokens("\n".join(fitted), QUERY_RESULT_MAX_TOKENS),
                commissions=shown[:kept_rows],
            )

        item = matches[0]
        waiting_note = ""
        if item.status in ACTIVE_STATUSES:
            item, waiting_note = await self._waiting_words(item, lang)
        short = _short_id_for(item.id, own)
        stands = status_word(item.status, lang)
        if item.tokens > 0:
            stands = f"{stands} · {words['used'].format(tokens=tokens_text(item.tokens))}"
        head = f"[{short}] {item.title} ({stands})"
        if waiting_note:
            head += f" [{waiting_note}]"
        detail_lines = [head]
        if item.dispatch_text and item.dispatch_text.strip() != item.title.strip():
            detail_lines.append(
                words["detail_request"].format(
                    text=truncate_to_tokens(item.dispatch_text.strip(), QUERY_DETAIL_REQUEST_MAX_TOKENS)
                )
            )
        doing, milestone = await self._where_it_is_at(item)
        if doing:
            detail_lines.append(words["doing"].format(doing=doing))
        if milestone:
            detail_lines.append(
                words["milestone"].format(summary=truncate_to_tokens(milestone, QUERY_DETAIL_MILESTONE_MAX_TOKENS))
            )
        if item.status == "waiting_user":
            asked = pending_question_text(item, lang)
            if asked:
                detail_lines.append(words["asked"].format(question=asked))
        if item.result_summary:
            detail_lines.append(
                words["result"].format(summary=truncate_to_tokens(item.result_summary, QUERY_DETAIL_RESULT_MAX_TOKENS))
            )
        elif item.status_reason and item.status in ("failed", "blocked", "cancelled"):
            detail_lines.append(
                words["result"].format(summary=truncate_to_tokens(item.status_reason, QUERY_DETAIL_RESULT_MAX_TOKENS))
            )
        if item.status == "done":
            self._status_answered_at[lanlan_name] = now
        else:
            self._status_answered_at.pop(lanlan_name, None)
        return QueryAnswer(
            text=truncate_to_tokens("\n".join(detail_lines), QUERY_DETAIL_MAX_TOKENS),
            commissions=[item],
        )

    @staticmethod
    def _looked_at_again(commission: Commission) -> bool:
        """Whether a row of a query's answer is made from a new look at its commission (``_waiting_words``)."""
        return commission.route == "task_agent" and bool(commission.session_id)

    async def _waiting_words(self, commission: Commission, lang: str) -> tuple[Commission, str]:
        """Say, for a row of a query's answer, what a commission under way waits for and what waits for it; empty for neither.

        Returned with the commission as it was read for that: the row is
        made from the one look.

        That it rests and when it goes on; else the times its task agent
        set for itself that have not come; and the notes other sessions
        wrote to its session that were not handed over. Read from the
        ledger; no model is asked.
        """
        from datetime import datetime

        from config.prompts.prompts_nekopower_sessions import SESSION_QUERY_TEXTS

        if not self._looked_at_again(commission):
            return commission, ""
        words = _texts(SESSION_QUERY_TEXTS, lang)

        def at(moment: float) -> str:
            then, today = datetime.fromtimestamp(moment), datetime.fromtimestamp(now)
            return then.strftime("%H:%M" if then.date() == today.date() else "%m-%d %H:%M")

        parts: list[str] = []
        # Whether it rests and what would wake it, as of one look: read
        # apart, a commission that was woken in between would be said to
        # rest until the next of its times.
        seen, own, notes = await self._ledger.waiting_view(commission.id)
        # What time it is once that is read, and not when the query began:
        # a time that came while the ledger was asked has come.
        now = self._ledger._clock()
        if seen is None:
            return commission, ""
        if own and seen.resting:
            # One whose time has come and that could not be woken yet (the
            # quota is used up, say) does not go on "at" a time gone by.
            due = own[0].due_at
            parts.append(words["due"] if due <= now else words["resting"].format(time=at(due)))
        else:
            timers = [wake for wake in own if wake.reason == "timer"]
            # One whose time has come and that cannot go on yet (the
            # commission waits for its user's answer, say) is not "the
            # next": told apart from those that are still to come.
            due = [wake for wake in timers if wake.due_at <= now]
            ahead = [wake for wake in timers if wake.due_at > now]
            if due:
                parts.append(words["wakes_due"].format(count=len(due)))
            if ahead:
                parts.append(words["wakes"].format(count=len(ahead), time=at(ahead[0].due_at)))
        if notes:
            parts.append(words["notes"].format(count=notes))
        return seen, "; ".join(parts)

    # -- what a new session is told ---------------------------------------

    async def brief(self, *, lanlan_name: str, lang: str = "en") -> list[str]:
        """Return what is under way, one line each, for a new session's opening prompt.

        Her session is replaced every few turns and forgets; this is how the
        next one learns what she has going. Only her own commissions that are
        queued, at work or waiting for the user, within the query's limits.
        No model is asked.
        """
        from config.nekopower_settings import QUERY_LEDGER_ROWS, QUERY_ROW_MAX_TOKENS
        from config.prompts.prompts_nekopower_brain import QUERY_TEXTS
        from utils.tokenize import truncate_to_tokens

        lang = prompt_language(lang)
        if not self._is_enabled():
            return []
        await self.expire_deferred()
        words = _texts(QUERY_TEXTS, lang)
        rows = await self._ledger.select(
            lanlan_name=lanlan_name, statuses={"queued", "working", "waiting_user"}, oldest_first=True
        )
        lines: list[str] = []
        for commission in [item for item in rows if item.parent_id is None][:QUERY_LEDGER_ROWS]:
            line = f"- [{status_word(commission.status, lang)}] {commission.title}"
            asking = waiting_row(line, commission, words["asked"], lang) if commission.status == "waiting_user" else ""
            lines.append(asking or truncate_to_tokens(line, QUERY_ROW_MAX_TOKENS))
        return lines

    # -- turn check -------------------------------------------------------

    async def _run_external_turn_check_action(
        self,
        *,
        verdict_kind: str,
        task: str,
        user_text: str,
        lanlan_name: str,
        lang: str,
        request: DecisionRequest,
        conversation_id: str | None,
        source_message_ref: str | None,
        generation: int,
        looked_up_status: bool,
        result: TurnCheck,
        created_at: float | None = None,
        turn_key: str = "",
    ) -> TurnCheck:
        """Execute the external-task branch for ``unable``, ``claimed_done``, or ``promised``.

        ``turn_key`` names the checked turn for main_server ("" when unknown):
        what was handed over for her goes back with it, so that her
        conversation shows it in the turn she agreed in.
        """
        from config.nekopower_settings import SELF_SETTINGS_TURN_CHECK_TTL_SECONDS, TURN_CHECK_ENABLED
        from config.prompts.prompts_nekopower_brain import TURN_CHECK_TEXTS

        words = _texts(TURN_CHECK_TEXTS, lang)
        if verdict_kind == "unable":
            request.dispatch_text, request.user_text = task, user_text
            # Local matching only, as a query does: no second model call.
            probe_res = await self._decision.probe(request, ask_model=False)
            no_room = probe_res.kind == "new" and await self._disk_shortage() is not None
            # After everything waited for: what is said now must hold now.
            if not TURN_CHECK_ENABLED or not self._is_enabled():
                result.skipped = "disabled"
                return result
            if generation != self._dispatch_generation:
                result.skipped = "stopped"
                return result
            if (
                created_at is not None
                and self._ledger._clock() - float(created_at) > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS
            ):
                result.skipped = "expired"
                return result
            if no_room:
                # She said it cannot be done, and it cannot: a dispatch would be refused.
                result.skipped = "low_disk"
            elif probe_res.kind == "new":
                await self._reporter.turn_notice(lanlan_name, reason="can_do", text=words["can_do"].format(task=task))
                result.action = "corrected"
        elif verdict_kind == "claimed_done":
            record_state = await self._match_record_status(lanlan_name, f"{task} {user_text}")
            if not TURN_CHECK_ENABLED or not self._is_enabled():
                result.skipped = "disabled"
                return result
            if generation != self._dispatch_generation:
                result.skipped = "stopped"
                return result
            if (
                created_at is not None
                and self._ledger._clock() - float(created_at) > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS
            ):
                result.skipped = "expired"
                return result
            if record_state != "done":
                reason = "looked_up" if looked_up_status else (record_state or "no_record")
                await self._reporter.turn_notice(
                    lanlan_name,
                    reason=reason,
                    text=words[reason].format(task=task),
                    delivery_mode="passive" if looked_up_status else "proactive",
                )
                result.action = "asked" if looked_up_status else "corrected"
        elif verdict_kind == "promised":
            if generation != self._dispatch_generation:
                # Everything was stopped while this turn was being judged. A
                # promise from before the stop is not made into work after it.
                result.skipped = "stopped"
                return result
            # Her word is what gives the order; it is filed in her name.
            receipt = await self.dispatch(
                task,
                lanlan_name=lanlan_name,
                user_text=user_text,
                conversation_id=conversation_id,
                lang=lang,
                source="promised",
                source_message_ref=source_message_ref,
                generation=generation,
            )
            result.receipt = receipt
            result.action = "dispatched"
            result.model_calls += receipt.model_calls
            failed = receipt.kind in _RECEIPTS_TO_ACT_ON
            reason = "promised_failed" if failed else "filed"
            receipt_text = receipt.text(lang)
            handed_over = receipt.kind in _RECEIPTS_HANDED_OVER and not receipt.left_running
            await self._reporter.turn_notice(
                lanlan_name,
                reason=reason,
                text=words[reason].format(receipt=receipt_text),
                # So a stop that left some of a project's work going on: the
                # user is not to take it all for stopped meanwhile.
                delivery_mode="proactive" if failed or receipt.left_running else "passive",
                commission=receipt.first,
                filed_task=(
                    {"turn_key": turn_key, "task": task, "receipt": receipt_text}
                    if turn_key and handed_over else None
                ),
            )
        return result

    async def check_turn(
        self,
        *,
        lanlan_name: str,
        user_text: str,
        reply_text: str,
        conversation_id: str | None = None,
        source_message_ref: str | None = None,
        lang: str = "en",
        external_intent: float | None = None,
        event_id: str | None = None,
        settings_write_generation: int | None = None,
        user_turn_serial: int | None = None,
        builtin_toolkit: bool = True,
        before_text: str = "",
    ) -> TurnCheck:
        """Check a finished turn in which she called no task tool.

        ``external_intent`` is the score the input-time model gave the user's
        sentence, or None when there is none. ``before_text`` is what she had
        said before that sentence, which may be a mere "go ahead" to it. See
        the module docstring.
        """
        from config.nekopower_settings import (
            SELF_SETTINGS_TURN_CHECK_TTL_SECONDS,
            TURN_CHECK_ENABLED,
            TURN_CHECK_REPLY_MAX_TOKENS,
            TURN_CHECK_STATUS_ANSWER_SECONDS,
            TURN_CHECK_USER_TEXT_MAX_TOKENS,
        )
        from utils.turn_check import (
            looks_like_builtin_request,
            looks_like_settings_request,
            looks_like_strict_neko_setting,
            user_turn_key,
        )

        lang = prompt_language(lang)
        # Anchor TTL at check_turn() entry BEFORE awaiting _request() or judge_turn().
        check_started_at = self._ledger._clock()
        # Only this turn's check may lean on an answer given in it.
        answered_at = self._status_answered_at.pop(lanlan_name, None)
        if not TURN_CHECK_ENABLED or not self._is_enabled():
            return TurnCheck("skipped", skipped="disabled")
        # As of the turn that is being checked; see the "promised" verdict below.
        generation = self._dispatch_generation
        # Of the words as they were sent, before they are cut for the judge.
        turn_key = user_turn_key(conversation_id, user_turn_serial, user_text)
        user_text = await _turn_check_text(user_text, TURN_CHECK_USER_TEXT_MAX_TOKENS)
        reply_text = await _turn_check_text(reply_text, TURN_CHECK_REPLY_MAX_TOKENS)
        # Long inputs yield before the first lookup. The host may have
        # closed its ledger or been disabled while the tokenizer ran.
        if not self._is_enabled():
            return TurnCheck("skipped", skipped="disabled")
        if not user_text or not reply_text:
            return TurnCheck("skipped", skipped="empty")
        request = await self._request(user_text, "", lanlan_name, lang)
        has_external_cap = bool(request.plugins or request.task_agent_available)
        external_gate_passed = has_external_cap and looks_like_a_task(
            external_intent, user_text, request.plugins
        )
        settings_candidate = looks_like_settings_request(user_text, reply_text)
        # Something she can do herself through her toolkit (play a song...).
        # main_server sends the user turn's serial only when she called no
        # toolkit in it, the same condition as its NekoPower-off gate.
        builtin_candidate = (
            builtin_toolkit
            and isinstance(user_turn_serial, int)
            and not isinstance(user_turn_serial, bool)
            and looks_like_builtin_request(user_text, reply_text)
        )
        if not has_external_cap and not settings_candidate and not builtin_candidate:
            # Nothing could take a task or setting change whatever she said.
            return TurnCheck("skipped", skipped="no_capability")
        if has_external_cap and not external_gate_passed and not settings_candidate and not builtin_candidate:
            return TurnCheck("skipped", skipped="gate")

        verdict = await self._decision.judge_turn(user_text, reply_text, lang, before_text=before_text)
        if verdict.kind == "none":
            return TurnCheck("none", task="", model_calls=verdict.model_calls, scope="", raw_scope="")

        task = verdict.task or user_text
        raw_scope = verdict.raw_scope
        effective_scope = verdict.scope or "external"
        # Without the built-in toolkit (disabled, or a plugin holds its name)
        # nothing of hers runs a "builtin" request: an agent may.
        if effective_scope == "builtin" and not builtin_toolkit:
            effective_scope = "external"
        promoted_by_guard = False
        if effective_scope == "external" and looks_like_strict_neko_setting(user_text, task):
            effective_scope = "settings"
            promoted_by_guard = True

        result = TurnCheck(
            verdict.kind,
            task=task,
            model_calls=verdict.model_calls,
            scope=effective_scope,
            raw_scope=raw_scope,
            promoted_by_guard=promoted_by_guard,
        )
        looked_up_status = (
            answered_at is not None
            and self._ledger._clock() - answered_at <= TURN_CHECK_STATUS_ANSWER_SECONDS
        )
        resolved_event_id = str(event_id or "").strip() or uuid.uuid4().hex
        gate_label = (
            "settings_only"
            if not has_external_cap
            else ("settings_cue" if (settings_candidate and not external_gate_passed) else "external")
        )

        if effective_scope == "builtin":
            # Something she can do herself through her toolkit: never filed
            # for an agent. What follows is main_server's to do, which knows
            # the toolkit calls of the turn (main_logic.toolkit.turn_check).
            from config.nekopower_settings import TOOLKIT_TURN_CHECK_TTL_SECONDS

            if self._ledger._clock() - check_started_at > TOOLKIT_TURN_CHECK_TTL_SECONDS:
                result.skipped = "expired"
            elif not isinstance(user_turn_serial, int) or isinstance(user_turn_serial, bool):
                # She called the toolkit in this turn (its result told her
                # what happened), or main_server could not name the turn.
                result.skipped = "builtin"
            else:
                await self._reporter.builtin_turn_check(
                    lanlan_name,
                    event_id=resolved_event_id,
                    verdict=verdict.kind,
                    lang=lang,
                    user_turn_serial=user_turn_serial,
                    created_at=check_started_at,
                )
                result.action = "handoff_builtin"
        elif (
            effective_scope in ("settings", "both")
            and not settings_candidate
            and not external_gate_passed
        ):
            # Only the builtin gate let this turn in: a settings verdict is
            # skipped as it was before that gate existed.
            result.skipped = "no_capability" if not has_external_cap else "gate"
        elif effective_scope == "external":
            if not has_external_cap:
                result.skipped = "no_capability"
            elif not external_gate_passed:
                result.skipped = "gate"
            else:
                await self._run_external_turn_check_action(
                    verdict_kind=verdict.kind,
                    task=task,
                    user_text=user_text,
                    lanlan_name=lanlan_name,
                    lang=lang,
                    request=request,
                    conversation_id=conversation_id,
                    source_message_ref=source_message_ref,
                    generation=generation,
                    looked_up_status=looked_up_status,
                    result=result,
                    turn_key=turn_key,
                )
        elif effective_scope == "settings":
            if verdict.kind == "promised" and generation != self._dispatch_generation:
                result.skipped = "stopped"
            elif self._ledger._clock() - check_started_at > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS:
                result.skipped = "expired"
            else:
                await self._reporter.self_settings_turn_check(
                    lanlan_name,
                    event_id=resolved_event_id,
                    verdict=verdict.kind,
                    task=task,
                    user_text=user_text,
                    reply_text=reply_text,
                    conversation_id=conversation_id,
                    source_message_ref=source_message_ref,
                    lang=lang,
                    dispatch_generation=generation,
                    looked_up_status=looked_up_status,
                    allow_external_fallback=external_gate_passed,
                    raw_scope=raw_scope,
                    effective_scope=effective_scope,
                    promoted_by_guard=promoted_by_guard,
                    created_at=check_started_at,
                    settings_write_generation=settings_write_generation,
                )
                result.action = "handoff_settings"
        else:
            # effective_scope == "both": run external side (when external gate passed) AND
            # hand off the settings side with allow_external_fallback=False so
            # external work is never dispatched twice.
            if verdict.kind == "promised" and generation != self._dispatch_generation:
                result.skipped = "stopped"
            else:
                if external_gate_passed:
                    try:
                        await self._run_external_turn_check_action(
                            verdict_kind=verdict.kind,
                            task=task,
                            user_text=user_text,
                            lanlan_name=lanlan_name,
                            lang=lang,
                            request=request,
                            conversation_id=conversation_id,
                            source_message_ref=source_message_ref,
                            generation=generation,
                            looked_up_status=looked_up_status,
                            result=result,
                            turn_key=turn_key,
                        )
                    except Exception as exc:
                        logger.warning(
                            "[TurnCheckRoute] external action failed in scope=both "
                            "(lanlan=%s verdict=%s exc_type=%s); continuing settings handoff",
                            lanlan_name,
                            verdict.kind,
                            type(exc).__name__,
                        )
                if (
                    result.skipped != "stopped"
                    and not (verdict.kind == "promised" and generation != self._dispatch_generation)
                ):
                    if self._ledger._clock() - check_started_at > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS:
                        if not result.action:
                            result.skipped = "expired"
                    else:
                        await self._reporter.self_settings_turn_check(
                            lanlan_name,
                            event_id=resolved_event_id,
                            verdict=verdict.kind,
                            task=task,
                            user_text=user_text,
                            reply_text=reply_text,
                            conversation_id=conversation_id,
                            source_message_ref=source_message_ref,
                            lang=lang,
                            dispatch_generation=generation,
                            looked_up_status=looked_up_status,
                            allow_external_fallback=False,
                            raw_scope=raw_scope,
                            effective_scope=effective_scope,
                            promoted_by_guard=promoted_by_guard,
                            created_at=check_started_at,
                            settings_write_generation=settings_write_generation,
                        )
                        if not result.action:
                            result.action = "handoff_settings"
                elif (
                    result.skipped != "stopped"
                    and verdict.kind == "promised"
                    and generation != self._dispatch_generation
                    and not result.action
                ):
                    result.skipped = "stopped"

        logger.info(
            "[TurnCheckRoute] path=nekopower_on lanlan=%s gate=%s verdict=%s "
            "raw_scope=%s effective_scope=%s promoted_by_guard=%s "
            "allow_fallback=%s skipped=%s action=%s model_calls=%d",
            lanlan_name,
            gate_label,
            result.verdict,
            raw_scope or "-",
            effective_scope or "-",
            promoted_by_guard,
            bool(effective_scope == "settings" and external_gate_passed),
            result.skipped or "-",
            result.action or "-",
            result.model_calls,
        )
        return result

    async def complete_external_turn_check(
        self,
        *,
        lanlan_name: str,
        verdict: str,
        task: str,
        user_text: str,
        reply_text: str = "",
        conversation_id: str | None = None,
        source_message_ref: str | None = None,
        lang: str = "en",
        dispatch_generation: int | None = None,
        looked_up_status: bool = False,
        created_at: float | None = None,
    ) -> TurnCheck:
        """Complete a one-way external fallback bounced back from ``main_server``.

        Enforces the 60s wall-clock TTL and ``_dispatch_generation`` stop fence,
        preserves ``looked_up_status``, and NEVER re-calls ``judge_turn`` or
        bounces back to ``main_server``.
        """
        from config.nekopower_settings import (
            SELF_SETTINGS_TURN_CHECK_TTL_SECONDS,
            TURN_CHECK_ENABLED,
            TURN_CHECK_TASK_MAX_TOKENS,
            TURN_CHECK_USER_TEXT_MAX_TOKENS,
        )
        from utils.tokenize import truncate_to_tokens

        del reply_text
        lang = prompt_language(lang)
        if not TURN_CHECK_ENABLED or not self._is_enabled():
            return TurnCheck("skipped", skipped="disabled", scope="external")
        if verdict not in ("unable", "promised", "claimed_done"):
            return TurnCheck("skipped", skipped="invalid_verdict", scope="external")
        if created_at is not None:
            if self._ledger._clock() - float(created_at) > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS:
                return TurnCheck(verdict, skipped="expired", task=task, scope="external")
        if dispatch_generation is not None and int(dispatch_generation) != self._dispatch_generation:
            return TurnCheck(verdict, skipped="stopped", task=task, scope="external")

        bounded_user = truncate_to_tokens(" ".join(str(user_text or "").split()), TURN_CHECK_USER_TEXT_MAX_TOKENS)
        bounded_task = truncate_to_tokens(" ".join(str(task or "").split()), TURN_CHECK_TASK_MAX_TOKENS) or bounded_user
        if not bounded_user and not bounded_task:
            return TurnCheck("skipped", skipped="empty", scope="external")

        request = await self._request(bounded_user or bounded_task, "", lanlan_name, lang)
        if not TURN_CHECK_ENABLED or not self._is_enabled():
            return TurnCheck(verdict, skipped="disabled", task=bounded_task, scope="external")
        if created_at is not None:
            if self._ledger._clock() - float(created_at) > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS:
                return TurnCheck(verdict, skipped="expired", task=bounded_task, scope="external")
        if dispatch_generation is not None and int(dispatch_generation) != self._dispatch_generation:
            return TurnCheck(verdict, skipped="stopped", task=bounded_task, scope="external")
        if not request.plugins and not request.task_agent_available:
            return TurnCheck(verdict, skipped="no_capability", task=bounded_task, scope="external")

        effective_gen = int(dispatch_generation) if dispatch_generation is not None else self._dispatch_generation
        result = TurnCheck(verdict, task=bounded_task, model_calls=0, scope="external")
        await self._run_external_turn_check_action(
            verdict_kind=verdict,
            task=bounded_task,
            user_text=bounded_user,
            lanlan_name=lanlan_name,
            lang=lang,
            request=request,
            conversation_id=conversation_id,
            source_message_ref=source_message_ref,
            generation=effective_gen,
            looked_up_status=bool(looked_up_status),
            result=result,
            created_at=created_at,
        )
        logger.info(
            "[TurnCheckRoute] path=external_fallback lanlan=%s verdict=%s "
            "skipped=%s action=%s model_calls=%d",
            lanlan_name,
            result.verdict,
            result.skipped or "-",
            result.action or "-",
            result.model_calls,
        )
        return result

    async def _match_record_status(self, lanlan_name: str, text: str) -> str:
        """Classify matching commissions of hers as ``done``, ``still_under_way``, ``not_done``, or ``""``."""
        from config.nekopower_settings import QUERY_RECENT_SECONDS, SUPPLEMENT_MIN_OVERLAP

        rows = await self._ledger.select(lanlan_name=lanlan_name, statuses=ACTIVE_STATUSES)
        rows += await self._ledger.select(
            lanlan_name=lanlan_name,
            statuses=ENDED_STATUSES,
            updated_since=self._ledger._clock() - QUERY_RECENT_SECONDS,
        )
        # Later reading wins when one commission transitions between the two selects.
        by_id = {item.id: item for item in rows if item.parent_id is None}
        statuses = {
            item.status
            for item in by_id.values()
            if similarity(text, f"{commission_text(item)} {item.result_summary or ''}") >= SUPPLEMENT_MIN_OVERLAP
        }
        if "done" in statuses:
            return "done"
        if statuses & UNDER_WAY_STATUSES:
            return "still_under_way"
        if statuses & {"failed", "blocked", "cancelled"}:
            return "not_done"
        return ""

    # -- shutdown ---------------------------------------------------------

    async def close(self) -> None:
        """Stop the background work. Commissions keep the status they have."""
        self._closed = True
        for timer in self._deferred_timers.values():
            timer.cancel()
        self._deferred_timers.clear()
        if self._stopping:
            # A stop under way is finished first (within a bound), so its
            # plugin run is cancelled and its task agent closed.
            from config.nekopower_settings import HOST_CLOSE_STOP_WAIT_SECONDS

            await asyncio.wait(list(self._stopping), timeout=HOST_CLOSE_STOP_WAIT_SECONDS)
            # What is still not done is ended here: the ledger and the plugin
            # client it would go on to use are about to be closed.
            leftover = [task for task in self._stopping if not task.done()]
            for task in leftover:
                task.cancel()
            if leftover:
                logger.warning("%d stop(s) did not finish before the host closed", len(leftover))
                await asyncio.gather(*leftover, return_exceptions=True)
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
