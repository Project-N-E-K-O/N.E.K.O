# -*- coding: utf-8 -*-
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

"""Ties the NekoPower host (``nekopower/host``) to this process.

``mount_nekopower_host`` runs during startup and must stay free: it tells the
host how to read this process's switches and what to call for the things only
this process can do, and subscribes it to plugin lifecycle events. It does not
build the host, open its ledger, start a runtime or connect to anything; that
happens on the first dispatch.

What this process gives the host:

* the switches (master switch, plugin switch);
* the built-in tools, keyboard-and-mouse and browser control
  (``nekopower_builtins``), and a listener told when a commission begins and
  stops using them;
* ``send_report``: every report the host has stored in its outbox goes to the
  main server over the event bridge. How a commission ended keeps the shape of
  a ``task_result`` event. A question for the user, a correction and a late
  receipt are sentences for her; they travel as a ``proactive_message`` from
  the system, which the main server already knows how to wake her with or to
  keep for her next turn;
* the count of a task agent's model requests against the free daily quota of
  the agent model.

What it takes from the host: every commission that is filed or changes its
status becomes a ``task_update`` event, the one the task HUD has always been
fed with. ``hud`` keeps this process's view of them, so the status snapshot
and ``GET /tasks`` answer without touching the ledger. A task that waits for
the user carries what it asks (``question``), for the HUD to show with the
ways to answer; what a task agent's own task agents ask is carried by the
task shown above them (``sub_questions``), as they are not shown. A commission that stops waiting for the user, shown on the
HUD or not, is told as a ``nekopower_question`` event with no question and
the id of the one it asked (``question_id``): the card of that question is
closed wherever it is shown.
"""

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from . import _shared
from ._shared import _now_iso, logger
from .results import _emit_main_event, _send_main_event

_unsubscribe: Optional[Callable[[], Any]] = None

# How long a finished task stays in this process's view (the HUD shows it
# for a few seconds; a page that reloads meanwhile still finds it).
HUD_RETENTION_SECONDS = 300.0

# Ahead of plugin pushes of ordinary priority: a correction is only worth
# anything while what it corrects is still fresh.
_NOTICE_PRIORITY = 10

# Ledger status -> the status the task HUD is given.
_HUD_STATUS = {
    "queued": "queued",
    "working": "running",
    "waiting_user": "waiting_user",
    "done": "completed",
    "blocked": "blocked",
    "failed": "failed",
    "cancelled": "cancelled",
}
_HUD_ENDED = frozenset({"completed", "blocked", "failed", "cancelled"})
# Ended, and not merely stuck: work taken up after one of these is other work.
_HUD_OVER = frozenset({"completed", "failed", "cancelled"})
HUD_ACTIVE = frozenset({"queued", "running", "waiting_user"})


def nekopower_on() -> bool:
    """Whether NekoPower is on: the master switch alone.

    The main server reads a session the same way (``_is_agent_enabled``).
    With the master switch on, the task brain, host support and task agents
    are active even while plugins, the browser and the keyboard and mouse
    are all switched off.
    """
    return bool(_shared.Modules.analyzer_enabled)


def _plugins_enabled() -> bool:
    return bool((_shared.Modules.agent_flags or {}).get("user_plugin_enabled", False))


def _iso(timestamp: Optional[float]) -> Optional[str]:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(float(timestamp), timezone.utc).isoformat().replace("+00:00", "Z")


def hud_task(commission: Any) -> Optional[Dict[str, Any]]:
    """Return a commission as the task HUD knows tasks; None for one it does not show.

    A task agent started by another task agent is its parent's business and is
    not shown, as a query does not list it.
    """
    if commission.parent_id is not None:
        return None
    from nekopower.host.commission_archive import build_commission_ref, extract_outcome_brief

    status = _HUD_STATUS.get(commission.status, "queued")
    params: Dict[str, Any] = {"description": commission.title, "instruction": commission.dispatch_text}
    if commission.route == "plugin":
        task_type = "user_plugin"
        params["plugin_id"] = commission.plugin_id
        params["entry_id"] = commission.entry_id
    elif commission.route == "task_agent":
        task_type = "task_agent"
    else:
        # Filed, not yet decided who gets it done.
        task_type = "task"
    question = _page_question(commission) if status == "waiting_user" else None
    is_plan_wait = bool(isinstance(question, dict) and question.get("plan_approval"))
    task: Dict[str, Any] = {
        "id": commission.id,
        "status": status,
        "type": task_type,
        "start_time": _iso(commission.started_at or commission.created_at),
        "params": params,
        "lanlan_name": commission.lanlan_name,
        "commission_ref": build_commission_ref(
            commission.id,
            familiar=getattr(commission, "session_id", None),
            project=getattr(commission, "project", None),
            tab="plan" if is_plan_wait else "overview",
        ),
    }
    if status in _HUD_ENDED:
        task["end_time"] = _iso(commission.ended_at or commission.updated_at)
        brief_source = getattr(commission, "result_summary", None) or commission.status_reason or ""
        outcome_brief = extract_outcome_brief(brief_source)
        if outcome_brief:
            task["outcome_brief"] = outcome_brief
    if status in ("failed", "blocked", "cancelled"):
        task["error"] = commission.status_reason or None
    if is_plan_wait:
        task["has_plan"] = True
    # What it asks while it waits for the user, with the answers on offer.
    # Said as None otherwise: the page merges what it is sent into what it
    # has, and a question left out would stay on the card once answered.
    task["question"] = question
    return task


def _page_question(commission: Any) -> Optional[Dict[str, Any]]:
    """Return what a commission asks as a card shows it (structured fields + English fallback)."""
    from nekopower.host.reports import page_question

    return page_question(commission.question(), commission.lang or "en")


class HudTasks:
    """This process's view of the host's commissions, for the task HUD.

    A task agent's own task agents are not shown as tasks. What one of them
    asks while it waits for the user is shown with the task it was started
    for, the one the HUD shows (``sub_questions``, the one that asked first
    first): it is the user who is asked, and the HUD has nothing else to say
    that somebody there waits for her.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._ended_at: Dict[str, float] = {}
        # The task agent each one that a task agent started was started by.
        self._parents: Dict[str, str] = {}
        # By the task shown: what the task agents under it ask, by their ids.
        self._asked_below: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # Structured HUD ``ui_notice`` + English fallback brief for ended tasks, by task id.
        self._ui_notices: Dict[str, tuple[Dict[str, Any], str]] = {}

    def _prune(self) -> None:
        cutoff = self._clock() - HUD_RETENTION_SECONDS
        gone = {task_id for task_id, ended in self._ended_at.items() if ended < cutoff}
        for task_id in gone:
            self._ended_at.pop(task_id, None)
            self._tasks.pop(task_id, None)
            self._asked_below.pop(task_id, None)
            self._ui_notices.pop(task_id, None)
        if gone:
            for child_id in [child_id for child_id in self._parents if self._top(child_id) in gone]:
                self._parents.pop(child_id, None)

    def _top(self, commission_id: str) -> str:
        """Return the commission no task agent started that one descends from, as far as it is known here."""
        seen = {commission_id}
        while commission_id in self._parents:
            commission_id = self._parents[commission_id]
            if commission_id in seen:
                break
            seen.add(commission_id)
        return commission_id

    def _below(self, commission: Any) -> Optional[Dict[str, Any]]:
        """Take in the state of a task agent's own task agent; returns the task shown above it if what it shows changed."""
        self._parents[commission.id] = commission.parent_id
        top = self._top(commission.id)
        task = self._tasks.get(top)
        if task is None:
            # The task it was started for is not in view (let go of already): nothing to show
            # it with, and nothing kept of it, which nothing would let go of.
            self._parents.pop(commission.id, None)
            return None
        asked = self._asked_below.get(top, {})
        question = _page_question(commission) if commission.status == "waiting_user" else None
        if question is not None:
            from nekopower.host.commission_archive import build_commission_ref

            entry = {
                "id": commission.id,
                "name": commission.name or "",
                "title": commission.title or "",
                "question": question,
                "commission_ref": build_commission_ref(
                    commission.id,
                    familiar=getattr(commission, "session_id", None),
                    project=getattr(commission, "project", None),
                    tab="plan" if question.get("plan_approval") else "overview",
                ),
            }
            if asked.get(commission.id) == entry:
                return None
            asked[commission.id] = entry
            self._asked_below[top] = asked
        elif asked.pop(commission.id, None) is None:
            return None
        if not asked:
            self._asked_below.pop(top, None)
        task["sub_questions"] = list(asked.values())
        return task

    def update(self, commission: Any) -> Optional[Dict[str, Any]]:
        """Take in a commission's current state; returns the task the HUD is to be told of, or None.

        That is its own task; for a task agent's own task agent, the task
        shown above it, when what that one shows of it changed.
        """
        if commission.parent_id is not None:
            return self._below(commission)
        task = hud_task(commission)
        if task is None:
            return None
        # Always said, if only as none: the page merges what it is sent into what it has.
        task["sub_questions"] = list(self._asked_below.get(task["id"], {}).values())
        previous = self._tasks.get(task["id"])
        if previous is not None:
            # The plugin's display name was looked up once already.
            name = (previous.get("params") or {}).get("plugin_name")
            if name and task["type"] == "user_plugin":
                task["params"]["plugin_name"] = name
            if "familiar" in previous and task["type"] == "task_agent":
                # Who works on it, as it was last read: read anew before it is sent.
                task["familiar"] = previous["familiar"]
            if task["status"] == "running" and previous.get("doing"):
                task["doing"] = previous["doing"]
            if "has_artifacts" in previous:
                task["has_artifacts"] = bool(previous["has_artifacts"])
            if "has_plan" in previous and not task.get("has_plan"):
                task["has_plan"] = bool(previous["has_plan"])
        # The latest milestone its task agent reported stands while the work goes on: also
        # while it waits for the user, and kept while it is stuck (the card does not show it
        # then) for when it is taken up again. A task that is over keeps none, so work taken
        # up after it was over starts without one (``Ledger.latest_milestone`` reads it alike).
        # Always said, if only as none: the page merges what it is sent into what it has, and
        # a milestone left out would come back on the card of the work taken up again.
        kept = previous.get("milestone") if previous is not None and task["status"] not in _HUD_OVER else None
        task["milestone"] = kept or None
        self._tasks[task["id"]] = task
        if task["status"] in _HUD_ENDED:
            self._ended_at.setdefault(task["id"], self._clock())
            noted = self._ui_notices.get(task["id"])
            if noted is not None:
                notice, fallback_brief = noted
                task["ui_notice"] = dict(notice)
                if fallback_brief:
                    task["outcome_brief"] = fallback_brief
        else:
            self._ended_at.pop(task["id"], None)
            self._ui_notices.pop(task["id"], None)
            # Said as None explicitly: the page merges updates into its cached task,
            # so omitting ui_notice would keep a stale failure notice after resume.
            task["ui_notice"] = None
        self._prune()
        return task

    def note_ui_notice(
        self,
        commission_id: str,
        ui_notice: Dict[str, Any],
        *,
        outcome_brief: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Attach a structured ``ui_notice`` (and English fallback brief) to an ended HUD task.

        Compact HUD rows only need localized notice parts plus ``outcome_brief``; strip any
        long report body carried in ``prefix_text`` and record ``has_prefix`` so the frontend
        knows ``outcome_brief`` summarizes a real report rather than duplicating ``parts``.
        """
        if not commission_id or not isinstance(ui_notice, dict) or not ui_notice:
            return None
        brief = str(outcome_brief or "").strip()
        notice_copy = dict(ui_notice)
        raw_prefix = notice_copy.pop("prefix_text", None)
        if isinstance(raw_prefix, str) and raw_prefix.strip():
            notice_copy.pop("joiner", None)
            notice_copy["has_prefix"] = True
        self._ui_notices[commission_id] = (notice_copy, brief)
        while len(self._ui_notices) > 256:
            self._ui_notices.pop(next(iter(self._ui_notices)))
        task = self._tasks.get(commission_id)
        if task is None or task.get("status") not in _HUD_ENDED:
            return None
        changed = task.get("ui_notice") != notice_copy
        task["ui_notice"] = notice_copy
        if brief and task.get("outcome_brief") != brief:
            task["outcome_brief"] = brief
            changed = True
        return task if changed else None

    def doing(self, commission_id: str, doing_text: str) -> Optional[Dict[str, Any]]:
        """Update the current ``doing`` line for a running task; returns the task when changed."""
        task = self._tasks.get(commission_id)
        if task is None or task.get("status") != "running":
            return None
        text = str(doing_text or "").strip()
        if task.get("doing", "") == text:
            return None
        task["doing"] = text
        return task

    def milestone(self, commission_id: str, milestone_text: str) -> Optional[Dict[str, Any]]:
        """Note the latest milestone a task agent reported on a task under way; returns the task when changed."""
        task = self._tasks.get(commission_id)
        if task is None or task.get("status") in _HUD_ENDED:
            return None
        text = str(milestone_text or "").strip()
        if not text or task.get("milestone", "") == text:
            return None
        task["milestone"] = text
        return task

    def restore_milestone(self, commission_id: str, milestone_text: str) -> Optional[Dict[str, Any]]:
        """Put back the milestone the ledger has for a task under way that shows none; returns the task when changed.

        Its card may have been rebuilt without the one it had: dropped from
        this view after it was stuck a while (``_prune``), or read anew by a
        process that came after (``ready_host``). One it shows already is
        not touched: what was pushed since is as new as what the ledger says.
        """
        task = self._tasks.get(commission_id)
        if task is None or task.get("status") in _HUD_ENDED or task.get("milestone"):
            return None
        text = str(milestone_text or "").strip()
        if not text:
            return None
        task["milestone"] = text
        return task

    def progress(self, commission_id: str, update: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Note the progress of a running task; returns the task, or None if it is not running."""
        task = self._tasks.get(commission_id)
        if task is None or task.get("status") != "running":
            return None
        for key in ("progress", "stage", "message", "step", "step_total"):
            if update.get(key) is not None:
                task[key] = update[key]
        return task

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        self._prune()
        task = self._tasks.get(task_id)
        return dict(task) if task is not None else None

    def all(self) -> List[Dict[str, Any]]:
        """Return every task still in view: under way, and ended a short while ago."""
        self._prune()
        return [dict(task) for task in self._tasks.values()]

    def active(self) -> List[Dict[str, Any]]:
        return [task for task in self.all() if task.get("status") in HUD_ACTIVE]

    def clear(self) -> None:
        self._tasks.clear()
        self._ended_at.clear()
        self._parents.clear()
        self._asked_below.clear()
        self._ui_notices.clear()


hud = HudTasks()

# task_update events go out one at a time, in the order the changes happened;
# that a commission stopped waiting for the user goes out among them.
_QUESTION_CLOSED = "question_closed"
# The id of what each commission that waits for the user asks. The ledger
# lets go of the question as the commission stops waiting; which one that
# was is said then, so that a card of the next one, shown already, stays.
_asked: Dict[str, str] = {}
_updates: Optional["asyncio.Queue[Dict[str, Any]]"] = None
_updates_worker: Optional["asyncio.Task[None]"] = None


async def _send_updates() -> None:
    from .plugin_host import _get_plugin_friendly_name

    assert _updates is not None
    while True:
        task = await _updates.get()
        try:
            doing_only = bool(task.pop("_doing_only", False))
            if task.get("type") == _QUESTION_CLOSED:
                await _emit_main_event(
                    "nekopower_question",
                    task.get("lanlan_name"),
                    task_id=task.get("id"),
                    question_id=task.get("question_id") or "",
                    question=None,
                )
                continue
            params = task.get("params") or {}
            plugin_id = params.get("plugin_id")
            if task.get("type") == "user_plugin" and plugin_id and not params.get("plugin_name"):
                # The HUD shows the plugin by its display name. Cached; one
                # local request when the cache is cold.
                name = await _get_plugin_friendly_name(str(plugin_id))
                if name:
                    params["plugin_name"] = name
                    kept = hud._tasks.get(task["id"])
                    if kept is not None:
                        kept.setdefault("params", {})["plugin_name"] = name
            if task.get("type") == "task_agent":
                task_id_str = str(task["id"])
                # High-frequency doing ticks reuse cached familiar/archive metadata once populated.
                if doing_only and task.get("familiar") is not None and task_id_str not in _familiar_unread:
                    pass
                else:
                    # Which familiar works on it and what level that has: counted from the
                    # ledger. Said as None where none does, the page merging what it is sent.
                    found = await _familiar_of(task_id_str)
                    if task_id_str in _familiar_unread:
                        # The reading failed: who was read to work on it before stands, and a card
                        # that named its familiar goes on naming it. What the view holds now, not
                        # what this task carried when it was queued: a reading that came in since
                        # is the later one.
                        current = hud._tasks.get(task["id"])
                        if current is not None:
                            task["familiar"] = current.get("familiar")
                        else:
                            task.setdefault("familiar", None)
                    else:
                        task["familiar"] = found
                    flags = await _archive_flags_of(task_id_str)
                    if flags is not None:
                        task["has_artifacts"] = bool(flags.get("has_artifacts"))
                        task["has_plan"] = bool(flags.get("has_plan") or task.get("has_plan"))
                    # A card rebuilt without the milestone it had (dropped from this view
                    # while it was stuck, say): the ledger still has it.
                    await _restore_milestone(task)
                    kept = hud._tasks.get(task["id"])
                    if kept is not None:
                        kept["familiar"] = task["familiar"]
                        if flags is not None:
                            kept["has_artifacts"] = task["has_artifacts"]
                            kept["has_plan"] = task["has_plan"]
            await _emit_main_event("task_update", task.get("lanlan_name"), task=task)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("[Agent] task_update not sent: task_id=%s error=%s", task.get("id"), e)
        finally:
            _updates.task_done()


# The tasks whose familiar could not be read (the reading failed, which is not the same as
# nobody working on it): read again when a page next asks for the tasks, whether or not
# anything of the task changes meanwhile.
_familiar_unread: set[str] = set()


async def _familiar_of(commission_id: str) -> Optional[Dict[str, Any]]:
    """Return who works on a commission, for its card; None where nobody is known to, or the reading fails.

    A reading that fails is kept for another try (``_familiar_unread``).
    """
    host = peek_host()
    if host is None:
        return None
    try:
        found = await host.familiar_of(commission_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        _familiar_unread.add(commission_id)
        logger.debug("[Agent] reading the familiar of task %s failed", commission_id, exc_info=True)
        return None
    _familiar_unread.discard(commission_id)
    return found


async def _archive_flags_of(commission_id: str) -> Optional[Dict[str, bool]]:
    """Return ``{has_plan, has_diff, has_artifacts}`` for one commission; None if unreadable."""
    host = peek_host()
    if host is None:
        return None
    ledger = getattr(host, "ledger", None)
    reader = getattr(ledger, "get_commission_archive_flags", None)
    if not callable(reader):
        return None
    try:
        rows = await reader([commission_id])
        return rows.get(commission_id, {"has_plan": False, "has_diff": False, "has_artifacts": False})
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("[Agent] reading archive flags of task %s failed", commission_id, exc_info=True)
        return None


async def _milestone_of(commission_id: str) -> str:
    """Return the latest milestone the ledger has for a commission under way, cut for its card; empty for none or unreadable."""
    host = peek_host()
    if host is None:
        return ""
    reader = getattr(getattr(host, "ledger", None), "latest_milestone", None)
    if not callable(reader):
        return ""
    try:
        text = await reader(commission_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("[Agent] reading the milestone of task %s failed", commission_id, exc_info=True)
        return ""
    if not text:
        return ""
    from config.nekopower_settings import MILESTONE_MAX_TOKENS
    from utils.tokenize import truncate_to_tokens

    return truncate_to_tokens(" ".join(str(text).split()), MILESTONE_MAX_TOKENS)


async def _restore_milestone(task: Dict[str, Any]) -> None:
    """Fill in the milestone of a task under way whose card shows none, from the ledger; in place, and in this view."""
    if task.get("status") in _HUD_ENDED or task.get("milestone"):
        return
    task_id = str(task.get("id") or "")
    text = await _milestone_of(task_id)
    if not text:
        return
    hud.restore_milestone(task_id, text)
    kept = hud._tasks.get(task_id)
    if kept is not None and kept.get("status") not in _HUD_ENDED and kept.get("milestone"):
        task["milestone"] = kept["milestone"]


async def _read_familiars_again() -> None:
    """Read who works on each task whose reading failed before; one that fails again waits for the next time."""
    for task_id in sorted(_familiar_unread):
        kept = hud._tasks.get(task_id)
        if kept is None or kept.get("type") != "task_agent":
            # Gone from view, or no familiar's any more: nothing to show it with.
            _familiar_unread.discard(task_id)
            continue
        found = await _familiar_of(task_id)
        kept = hud._tasks.get(task_id)
        if task_id not in _familiar_unread and kept is not None:
            kept["familiar"] = found


def _queue_update(task: Dict[str, Any], *, doing_only: bool = False) -> None:
    global _updates, _updates_worker
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _updates is None:
        _updates = asyncio.Queue()
    if _updates_worker is None or _updates_worker.done():
        _updates_worker = loop.create_task(_send_updates())
        _shared.Modules._persistent_tasks.add(_updates_worker)
        _updates_worker.add_done_callback(_shared.Modules._persistent_tasks.discard)
    queued = dict(task, params=dict(task.get("params") or {}))
    if doing_only:
        queued["_doing_only"] = True
    _updates.put_nowait(queued)


def _on_commission_change(commission: Any, previous: Optional[str]) -> None:
    """A commission was filed or changed its status: the HUD is told.

    One that waited for the user and does not any more (answered here or
    elsewhere, stopped, over) has the card of its question closed: also one
    the HUD does not show, a task agent's own task agent, whose question the
    user is shown all the same.
    """
    task = hud.update(commission)
    if task is not None:
        _queue_update(task)
    if commission.status == "waiting_user":
        _asked[commission.id] = str((commission.question() or {}).get("id") or "")
    elif previous == "waiting_user":
        _queue_update(
            {
                "type": _QUESTION_CLOSED,
                "id": commission.id,
                "question_id": _asked.pop(commission.id, ""),
                "lanlan_name": commission.lanlan_name,
            }
        )


def _on_progress(commission: Any, update: Dict[str, Any]) -> None:
    """A direct plugin call reported progress: the HUD's bar moves."""
    task = hud.progress(commission.id, update)
    if task is not None:
        _queue_update(task)


def _on_doing(commission_id: str, doing_text: str) -> None:
    """A running task agent switched tools: push the throttled ``doing`` line to the HUD."""
    task = hud.doing(commission_id, doing_text)
    if task is not None:
        _queue_update(task, doing_only=True)


def _on_milestone(commission_id: str, milestone_text: str) -> None:
    """A task agent reported a milestone and works on: the HUD card shows it under what it is doing."""
    task = hud.milestone(commission_id, milestone_text)
    if task is not None:
        _queue_update(task, doing_only=True)


async def _on_governance_approval_opened(card: Dict[str, Any]) -> None:
    """Broadcast a newly opened ``Q<id>`` governance approval card to desktop web, chat, and HUD."""
    question = card.get("question")
    q_id = str((question or {}).get("id") or "") if isinstance(question, dict) else ""
    await _emit_main_event(
        "nekopower_question",
        card.get("lanlan_name") or None,
        task_id=card.get("task_id"),
        title=card.get("title") or "",
        route=card.get("route") or "messenger_governance",
        question_id=q_id,
        question=question,
    )


async def _on_governance_approval_closed(approval: Dict[str, Any]) -> None:
    """Broadcast close of a resolved or expired ``Q<id>`` approval card to all desktop surfaces."""
    q_id = str(approval.get("id") or "")
    if not q_id:
        return
    await _emit_main_event(
        "nekopower_question",
        approval.get("lanlan_name") or None,
        task_id=f"approval:{q_id}",
        question_id=q_id,
        question=None,
    )


async def send_report(item: Any) -> bool:
    """Deliver one outbox row to the main server. True once the bridge has taken it."""
    payload = dict(item.payload or {})
    if item.kind == "task_result":
        if (
            str(payload.get("channel") or "") == "task_agent"
            and payload.get("task_id")
            and "familiar" not in payload
        ):
            found = await _familiar_of(str(payload["task_id"]))
            if found is not None:
                payload["familiar"] = found
        if (
            payload.get("task_id")
            and isinstance(payload.get("ui_notice"), dict)
            and payload["ui_notice"]
        ):
            updated_task = hud.note_ui_notice(
                str(payload["task_id"]),
                payload["ui_notice"],
                outcome_brief=str(payload.get("outcome_brief") or ""),
            )
            if updated_task is not None:
                _queue_update(updated_task)
        return await _send_main_event({"event_type": "task_result", **payload, "timestamp": _now_iso()})
    if item.kind == "self_settings_turn_check":
        return await _send_main_event({
            "event_type": "self_settings_turn_check",
            **payload,
            "timestamp": _now_iso(),
        })
    if item.kind == "builtin_turn_check":
        return await _send_main_event({
            "event_type": "builtin_turn_check",
            **payload,
            "timestamp": _now_iso(),
        })
    text = str(payload.get("text") or "").strip()
    if not text:
        # Nothing to say; a row like this is not worth retrying.
        return True
    task_id = str(payload.get("task_id") or "")
    reason = str(payload.get("reason") or payload.get("receipt") or "")
    event = {
        "event_type": "proactive_message",
        "lanlan_name": payload.get("lanlan_name"),
        "text": text,
        "summary": text,
        "detail": text,
        "task_id": task_id,
        "channel": "nekopower",
        "source_kind": "system",
        "source_name": "",
        # A correction is something that went wrong; the rest is information.
        "status": "blocked" if item.kind == "correction" and reason != "filed" else "completed",
        "success": True,
        "delivery_mode": payload.get("delivery_mode") or "proactive",
        # For her only: neither a chat bubble nor a HUD toast shows it.
        # Unless the row says it is for the HUD: what NekoPower tells the
        # user of its own settings is shown to the user as it is written,
        # and goes into no model's context (its delivery mode is silent).
        "visibility": ["hud"] if "hud" in (payload.get("visibility") or ()) else [],
        "priority": _NOTICE_PRIORITY,
        "coalesce_key": f"nekopower:{item.kind}:{task_id or item.id}",
        "metadata": {"nekopower_kind": item.kind, "nekopower_reason": reason},
        "timestamp": _now_iso(),
    }
    if isinstance(payload.get("ui_notice"), dict) and payload["ui_notice"]:
        event["ui_notice"] = payload["ui_notice"]
    question = payload.get("card") or payload.get("question")
    if item.kind == "question" and task_id and isinstance(question, dict):
        # The parts of what is asked, for a card with the ways to answer; the
        # sentence above is hers to pass on all the same.
        event["question"] = question
        event["title"] = str(payload.get("title") or "")
        # Who does the work: a plugin called directly takes no sentence added to an approval.
        event["route"] = payload.get("route")
        if isinstance(payload.get("commission_ref"), dict):
            event["commission_ref"] = payload["commission_ref"]
    return await _send_main_event(event)


async def _count_task_agent_request(commission_id: str) -> bool:
    """Count one model request of a task agent against the free daily quota.

    The host asks only for a session whose requests go with the built-in
    free key (``nekopower/host/role_models.py``), as the plugin gateway
    counts its calls: a session sent to a model with a key of the user's
    own is never counted, whatever the task agent model is.
    """
    del commission_id
    from utils.config_manager import get_config_manager

    allowed, _info = await get_config_manager().aconsume_free_daily_quota(source="nekopower.task_agent", units=1)
    return bool(allowed)


async def _record_task_agent_tokens(commission_id: str, input_tokens: int, output_tokens: int) -> bool:
    """Record billable non-cached input and output tokens of a free-tier task agent call.

    Returns False once today's free quota has been reached; returns True while
    budget remains. Invoked only for sessions using the built-in free key.
    """
    del commission_id
    from utils.config_manager import get_config_manager

    cm = get_config_manager()
    record = getattr(cm, "arecord_free_daily_tokens", None)
    if not callable(record):
        return True
    info = await record(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        source="nekopower.task_agent",
    )
    return not bool(isinstance(info, dict) and info.get("exceeded"))


async def _check_task_agent_quota(commission_id: str, *, notify_if_exceeded: bool = True) -> bool:
    """Check today's shared free quota state off-loop without consuming a request unit.

    Returns False once any daily limit (requests, non-cached input tokens, or output
    tokens) has been reached by this or another process; returns True while budget
    remains.
    """
    del commission_id
    from utils.config_manager import get_config_manager

    cm = get_config_manager()
    get_status = getattr(cm, "aget_agent_quota_status", None)
    if not callable(get_status):
        return True
    info = await get_status(metered=True, notify_if_exceeded=notify_if_exceeded)
    return not bool(isinstance(info, dict) and info.get("exceeded"))


def _screen_capture_needs_the_user() -> bool:
    """Whether the keyboard and mouse can only be turned on by the user at the panel (Wayland display capture)."""
    import os
    import sys

    return sys.platform.startswith("linux") and (
        os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))
    )


# How long a task agent that asked for the plugins waits for them to come up. Under the
# minute a runtime that ends a call at one gives it; what is not up by then goes on in the
# background and is told as not yet.
_PLUGIN_ENABLE_WAIT_SECONDS = 40.0


class _HostCapabilityEnabler:
    """Turns on what a task agent that found it switched off asked the user to, once the user said yes.

    The host (``nekopower/host``) cannot reach the switches of this process;
    it is handed this (``CapabilityEnabler``). Turning one on is what the
    user's own switch does (``set_agent_flags``): the same checks, the same
    status sent to the pages. What the user chose at start is left as it was
    (``_persist_intent`` False): a task agent's request is for this run.
    Imports are made when asked: nothing here costs startup.
    """

    async def can_enable(self, capability: str) -> tuple[bool, str]:
        if not _shared.Modules.analyzer_enabled:
            return False, "NekoPower is switched off"
        if capability == "plugins":
            return True, ""
        from .capabilities import _browser_availability, _keyboard_mouse_availability

        if capability in ("browser", "headless_browser"):
            ready, reason = await asyncio.to_thread(_browser_availability)
            return (True, "") if ready else (False, reason or "no usable browser")
        if capability == "keyboard_mouse":
            if _screen_capture_needs_the_user():
                return False, "the screen capture has to be allowed by the user at the panel first"
            availability = await asyncio.to_thread(_keyboard_mouse_availability)
            if availability.get("ready"):
                return True, ""
            return False, str((availability.get("reasons") or ["unavailable"])[0])
        return False, f"unknown capability {capability}"

    def may_request(self, capability: str) -> bool:
        """Whether a task agent may be told it can ask for this one here; nothing is looked at that takes time.

        Not the keyboard and mouse where the user has to share the screen at the panel first: asking
        would only end in a refusal.
        """
        if capability == "keyboard_mouse":
            return not _screen_capture_needs_the_user()
        return capability in ("browser", "headless_browser", "plugins")

    async def enable(
        self,
        capability: str,
        *,
        lanlan_name: Optional[str] = None,
        still_valid: Optional[Callable[[], bool]] = None,
        on_written: Optional[Callable[[], None]] = None,
    ) -> tuple[bool, str]:
        if not _shared.Modules.analyzer_enabled:
            return False, "NekoPower is switched off"
        from .api_routes import set_agent_flags

        if capability in ("browser", "headless_browser", "keyboard_mouse"):
            from .nekopower_builtins import (
                BUILTIN_GROUP_BROWSER,
                BUILTIN_GROUP_HEADLESS_BROWSER,
                BUILTIN_GROUP_KEYBOARD_MOUSE,
                _state,
            )

            group_by_capability = {
                "browser": (BUILTIN_GROUP_BROWSER, "browser_use_enabled"),
                "headless_browser": (BUILTIN_GROUP_HEADLESS_BROWSER, "headless_browser_enabled"),
                "keyboard_mouse": (BUILTIN_GROUP_KEYBOARD_MOUSE, "computer_use_enabled"),
            }
            group, flag = group_by_capability[capability]
            # ``_still_valid`` is looked at by the route at the moment it writes the switch, after the check
            # of this computer it awaits: the user's answer may have stopped standing by then.
            request: Dict[str, Any] = {flag: True, "lanlan_name": lanlan_name, "_persist_intent": False}
            if still_valid is not None:
                request["_still_valid"] = still_valid
                if on_written is not None:
                    # Called by the route as it writes the switch itself (``CapabilityEnabler``).
                    request["_on_written"] = on_written
            await set_agent_flags(request)
            ready, reason = _state(group)
            return (True, "") if ready else (False, reason or "not ready")
        if capability == "plugins":
            return await self._enable_plugins(lanlan_name, still_valid=still_valid, on_written=on_written)
        return False, f"unknown capability {capability}"

    async def _enable_plugins(
        self,
        lanlan_name: Optional[str],
        *,
        still_valid: Optional[Callable[[], bool]] = None,
        on_written: Optional[Callable[[], None]] = None,
    ) -> tuple[bool, str]:
        """Turn the plugins on, or wait for the start that is under way, and say whether they came up.

        A start under way is shared, not started over: another ``set_agent_flags`` would end it
        (``PLUGIN_ENABLE_SUPERSEDED``) and the first to ask would be told it failed. The task waited
        for is the one the switch's own call made (``_on_plugin_task``), not whatever the global
        holds after that call awaited; and one that was ended by a newer start, with the switch
        still on, is followed to that one, within the same time. One that came up is followed to a
        newer start only if the switch went off in between: a newer request to turn on what was on
        already (the user's switch sent again) does not undo what came up.
        """
        from nekopower.host import mount

        from .api_routes import PLUGIN_ENABLE_SUPERSEDED, set_agent_flags

        modules = _shared.Modules

        def switch_on() -> bool:
            return bool(modules.analyzer_enabled and (modules.agent_flags or {}).get("user_plugin_enabled", False))

        def finished(task: Any) -> Any:
            if task is None or not task.done() or task.cancelled() or task.exception() is not None:
                return None
            return task.result()

        loop = asyncio.get_running_loop()
        deadline = loop.time() + _PLUGIN_ENABLE_WAIT_SECONDS
        # Counted before the start waited for is taken: a put-off after it is seen (``user_plugin_switch_offs``).
        offs = modules.user_plugin_switch_offs
        existing = modules.user_plugin_enable_task
        if switch_on() and existing is not None and not existing.done():
            starting = existing
        elif switch_on() and (existing is None or finished(existing) == (True, "")):
            # On and up already (the user's own switch): nothing to start.
            mount.notify_plugins_changed()
            return True, ""
        else:
            if still_valid is not None and not still_valid():
                return False, "switched off"
            made: list[Any] = []
            request: Dict[str, Any] = {
                "user_plugin_enabled": True,
                "lanlan_name": lanlan_name,
                "_persist_intent": False,
                "_on_plugin_task": made.append,
            }
            if still_valid is not None:
                request["_still_valid"] = still_valid
                if on_written is not None:
                    request["_on_written"] = on_written
            await set_agent_flags(request)
            if not made and still_valid is not None and not still_valid():
                # The route did not start the plugins: the answer stopped standing.
                return False, "switched off"
            starting = made[-1] if made else modules.user_plugin_enable_task
        # The tasks themselves, not their ``id``: a task let go of gives its address to a new one.
        seen: list[Any] = []
        came_up = False
        while True:
            if starting is not None:
                seen.append(starting)
            if starting is not None and not starting.done():
                remaining = deadline - loop.time()
                if remaining > 0:
                    await asyncio.wait({starting}, timeout=remaining)
                if not starting.done():
                    return False, "the plugins are still starting; try again in a moment"
            replacement = modules.user_plugin_enable_task
            can_follow = (
                switch_on() and replacement is not None and not any(replacement is task for task in seen)
            )
            if starting is not None and starting.cancelled():
                # Ended by a newer toggle's own cleanup, or by shutdown: followed if a newer start is there.
                if can_follow:
                    starting, offs = replacement, modules.user_plugin_switch_offs
                    continue
                return False, "starting the plugin server was cancelled"
            if starting is not None and starting.exception() is not None:
                return False, "starting the plugin server failed"
            outcome = finished(starting)
            came_up = outcome == (True, "")
            if came_up and can_follow and modules.user_plugin_switch_offs != offs:
                # Switched off and on while this one finished (its status update was awaited): the newer
                # start decides, within the same time.
                starting, offs = replacement, modules.user_plugin_switch_offs
                continue
            if isinstance(outcome, tuple) and len(outcome) == 2 and not outcome[0]:
                reason = str(outcome[1] or "the plugin server did not come up")
                if reason == PLUGIN_ENABLE_SUPERSEDED and can_follow:
                    starting, offs = replacement, modules.user_plugin_switch_offs
                    continue
                return False, reason
            break
        if not switch_on():
            if came_up:
                # Up, and then switched off (the user at the panel, or NekoPower as a whole).
                return False, "the plugins were switched off meanwhile"
            return False, "no plugin could be started (none installed, or the plugin server did not come up)"
        # The host's plugin list is fetched again at once.
        mount.notify_plugins_changed()
        return True, ""


def _memory_server_base_url() -> str:
    """Resolve the local memory_server base URL inside L6 (never imported by nekopower/host)."""
    from config import MEMORY_SERVER_PORT

    return f"http://127.0.0.1:{int(MEMORY_SERVER_PORT)}"


class HttpMemoryBridge:
    """L6 HTTP-backed read-only ``MemoryBridge`` talking to ``app/memory_server``.

    Enforces ``MemoryAccessPolicy`` fail-closed before every HTTP call:
    - Uses ``GET /internal/memory/{name}/persona`` (never ``/get_persona``).
    - Injects ``policy.subjects`` on the host side; callers never pass subjects
      from LLM tool arguments.
    - Never writes to ``legacy_private`` memory or marks follow-up topics surfaced.
    """

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        client_provider: Optional[Callable[[], Any]] = None,
        timeout_seconds: float = 3.0,
    ) -> None:
        self._base_url = base_url.rstrip("/") if isinstance(base_url, str) and base_url.strip() else None
        self._client_provider = client_provider
        self._timeout_seconds = max(0.5, float(timeout_seconds))

    def _url(self, path: str) -> str:
        root = self._base_url if self._base_url is not None else _memory_server_base_url()
        return f"{root}{path}"

    def _client(self) -> Any:
        if self._client_provider is not None:
            return self._client_provider()
        from utils.internal_http_client import get_internal_http_client

        return get_internal_http_client()

    @staticmethod
    def _encode_name(lanlan_name: str) -> str:
        from urllib.parse import quote

        return quote(str(lanlan_name or "").strip(), safe="")

    async def get_persona(
        self,
        lanlan_name: str,
        *,
        policy: Any,
    ) -> Optional[Dict[str, Any]]:
        norm = policy.normalized()
        encoded = self._encode_name(lanlan_name)
        if not encoded or norm.scope != "main":
            return None
        try:
            resp = await self._client().get(
                self._url(f"/internal/memory/{encoded}/persona"),
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] get_persona failed (exc_type=%s)", type(exc).__name__)
            return None

    async def query_memory(
        self,
        lanlan_name: str,
        query: str,
        *,
        time_spec: str = "",
        budget_ms: int = 800,
        language: Optional[str] = None,
        policy: Any,
    ) -> Dict[str, Any]:
        empty: Dict[str, Any] = {"results": [], "query": query, "candidates_total": 0, "elapsed_ms": 0.0}
        norm = policy.normalized()
        encoded = self._encode_name(lanlan_name)
        if not encoded or norm.scope == "none":
            return empty
        if norm.scope == "scoped" and not norm.subjects:
            # Fail closed: scoped sessions without authorized subjects never touch legacy private corpus.
            return empty
        body: Dict[str, Any] = {
            "query": str(query or "").strip(),
            "budget_ms": max(50, min(int(budget_ms), 5000)),
        }
        if time_spec and str(time_spec).strip():
            body["time"] = str(time_spec).strip()
        if language:
            body["language"] = str(language)
        if norm.scope == "scoped":
            body["subjects"] = [item.to_dict() for item in norm.subjects]
        try:
            resp = await self._client().post(
                self._url(f"/query_memory/{encoded}"),
                json=body,
                timeout=max(self._timeout_seconds, (body["budget_ms"] / 1000.0) + 1.5),
            )
            if resp.status_code != 200:
                return empty
            data = resp.json()
            return data if isinstance(data, dict) else empty
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] query_memory failed (exc_type=%s)", type(exc).__name__)
            return empty

    async def get_turn_context(
        self,
        lanlan_name: str,
        text: str,
        *,
        budget_ms: int = 800,
        language: Optional[str] = None,
        session_started_at: Optional[float] = None,
        policy: Any,
    ) -> Dict[str, Any]:
        empty: Dict[str, Any] = {"result": "unavailable", "context": "", "memory_ids": [], "tokens": 0}
        norm = policy.normalized()
        encoded = self._encode_name(lanlan_name)
        if not encoded or norm.scope != "main":
            return empty
        body: Dict[str, Any] = {
            "text": str(text or ""),
            "budget_ms": max(50, min(int(budget_ms), 5000)),
        }
        if language:
            body["language"] = str(language)
        if session_started_at is not None:
            body["session_started_at"] = float(session_started_at)
        try:
            resp = await self._client().post(
                self._url(f"/internal/memory/{encoded}/turn_context"),
                json=body,
                timeout=max(self._timeout_seconds, (body["budget_ms"] / 1000.0) + 1.5),
            )
            if resp.status_code != 200:
                return empty
            data = resp.json()
            return data if isinstance(data, dict) else empty
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] get_turn_context failed (exc_type=%s)", type(exc).__name__)
            return empty

    async def get_scoped_context(
        self,
        lanlan_name: str,
        *,
        language: Optional[str] = None,
        policy: Any,
        expand_cross_group_participants: bool = False,
        cross_group_excluded_accounts: Sequence[str] = (),
    ) -> str:
        norm = policy.normalized()
        encoded = self._encode_name(lanlan_name)
        if not encoded or norm.scope != "scoped" or not norm.subjects:
            return ""
        body: Dict[str, Any] = {"subjects": [item.to_dict() for item in norm.subjects]}
        if language:
            body["language"] = str(language)
        if expand_cross_group_participants or getattr(norm, "expand_cross_group", False):
            body["expand_cross_group_participants"] = True
            excluded = [str(x).strip() for x in (cross_group_excluded_accounts or ()) if str(x).strip()]
            if excluded:
                body["cross_group_excluded_accounts"] = excluded
        try:
            resp = await self._client().post(
                self._url(f"/internal/memory/{encoded}/scoped_context"),
                json=body,
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return ""
            return str(resp.text or "")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] get_scoped_context failed (exc_type=%s)", type(exc).__name__)
            return ""

    async def write_scoped_fact(
        self,
        lanlan_name: str,
        *,
        subject: Any,
        text: str,
        importance: int = 5,
        source: str = "messenger_note",
        display_name: Optional[str] = None,
        language: Optional[str] = None,
        policy: Any,
        trust_tier: str = "T2",
    ) -> Dict[str, Any]:
        from nekopower.host.memory_bridge import is_reserved_team_subject

        norm = policy.normalized()
        encoded = self._encode_name(lanlan_name)
        clean_text = str(text or "").strip()
        if not encoded or not clean_text or norm.scope != "scoped":
            return {"status": "refused", "created": 0, "fact_ids": []}
        if is_reserved_team_subject(subject) and trust_tier not in ("T0", "T1"):
            return {"status": "forbidden_reserved_subject", "created": 0, "fact_ids": []}
        body: Dict[str, Any] = {
            "subject": subject.to_dict() if hasattr(subject, "to_dict") else dict(subject),
            "facts": [
                {
                    "text": clean_text,
                    "importance": max(1, min(int(importance), 10)),
                    "source": str(source or "messenger_note"),
                }
            ],
        }
        if display_name:
            body["display_name"] = str(display_name)
        if language:
            body["language"] = str(language)
        try:
            resp = await self._client().post(
                self._url(f"/internal/memory/{encoded}/scoped_facts"),
                json=body,
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return {"status": "error", "created": 0, "fact_ids": []}
            data = resp.json()
            return data if isinstance(data, dict) else {"status": "error", "created": 0, "fact_ids": []}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] write_scoped_fact failed (exc_type=%s)", type(exc).__name__)
            return {"status": "unavailable", "created": 0, "fact_ids": []}

    async def get_trust_profile(self, account_id: str) -> Optional[Dict[str, Any]]:
        clean = str(account_id or "").strip()
        if not clean:
            return None
        try:
            resp = await self._client().get(
                self._url("/internal/trust/profile"),
                params={"account_id": clean},
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] get_trust_profile failed (exc_type=%s)", type(exc).__name__)
            return None

    async def get_owner_identity(self) -> Dict[str, Any]:
        empty: Dict[str, Any] = {"loaded": False, "owner_entity_id": None, "accounts": []}
        try:
            resp = await self._client().get(
                self._url("/internal/identity/owner"),
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return empty
            data = resp.json()
            return data if isinstance(data, dict) else empty
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] get_owner_identity failed (exc_type=%s)", type(exc).__name__)
            return empty

    async def bind_qq_qr_owner_account(self, account_id: str) -> Dict[str, Any]:
        from utils import instance_access
        from config import MEMORY_SERVER_PORT
        path = "/internal/identity/owner/qq-qr-bind"
        try:
            key = await asyncio.to_thread(instance_access.instance_key)
            proof = instance_access.internal_service_proof(key, "POST", path, port=MEMORY_SERVER_PORT)
            resp = await self._client().post(
                self._url(path), json={"account_id": account_id},
                headers={instance_access.INTERNAL_SERVICE_HEADER: proof}, timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return {"persisted": False, "status_code": resp.status_code}
            data = resp.json()
            return data if isinstance(data, dict) else {"persisted": False}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] QR binding unavailable (%s)", type(exc).__name__)
            return {"persisted": False, "reason": "unavailable"}

    async def bind_owner_account(self, account_id: str, *, bound_by: str = "user_ui") -> Dict[str, Any]:
        clean = str(account_id or "").strip()
        if not clean:
            return {"persisted": False, "reason": "invalid_account_id"}
        try:
            resp = await self._client().post(
                self._url("/internal/identity/owner/bind"),
                json={"account_id": clean, "bound_by": str(bound_by or "user_ui")},
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return {"persisted": False, "status_code": resp.status_code}
            data = resp.json()
            return data if isinstance(data, dict) else {"persisted": False}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] bind_owner_account failed (exc_type=%s)", type(exc).__name__)
            return {"persisted": False, "reason": "unavailable"}

    async def unbind_owner_account(self, account_id: str) -> Dict[str, Any]:
        clean = str(account_id or "").strip()
        if not clean:
            return {"persisted": False, "reason": "invalid_account_id"}
        try:
            resp = await self._client().post(
                self._url("/internal/identity/owner/unbind"),
                json={"account_id": clean},
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return {"persisted": False, "status_code": resp.status_code}
            data = resp.json()
            return data if isinstance(data, dict) else {"persisted": False}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] unbind_owner_account failed (exc_type=%s)", type(exc).__name__)
            return {"persisted": False, "reason": "unavailable"}

    async def get_followup_topics(
        self,
        lanlan_name: str,
        *,
        policy: Any,
    ) -> Dict[str, Any]:
        empty: Dict[str, Any] = {"topics": [], "commitment": None}
        norm = policy.normalized()
        encoded = self._encode_name(lanlan_name)
        if not encoded or norm.scope != "main":
            return empty
        try:
            resp = await self._client().get(
                self._url(f"/followup_topics/{encoded}"),
                timeout=self._timeout_seconds,
            )
            if resp.status_code != 200:
                return empty
            data = resp.json()
            return data if isinstance(data, dict) else empty
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] get_followup_topics failed (exc_type=%s)", type(exc).__name__)
            return empty

    async def write_channel_experience(
        self,
        lanlan_name: str,
        *,
        key: str,
        title: str,
        summary: str,
        outcome: str = "",
        status: str = "completed",
        event_start_at: Optional[str] = None,
        event_end_at: Optional[str] = None,
        forget_keys: Sequence[str] = (),
    ) -> Dict[str, Any]:
        encoded = self._encode_name(lanlan_name)
        clean_fkeys = [str(k).strip() for k in (forget_keys or ()) if str(k).strip()][:8]
        if not encoded or not key or not title or not clean_fkeys:
            return {"ok": False, "result": "invalid_request", "id": ""}
        body: Dict[str, Any] = {
            "key": str(key).strip(),
            "kind": "channel",
            "source": "channel_digest",
            "title": str(title).strip(),
            "status": "ongoing" if status == "ongoing" else "completed",
            "summary": str(summary or "").strip(),
            "outcome": str(outcome or "").strip(),
            "forget_keys": clean_fkeys,
        }
        if event_start_at:
            body["event_start_at"] = str(event_start_at)
        if event_end_at:
            body["event_end_at"] = str(event_end_at)
        try:
            resp = await self._client().post(
                self._url(f"/internal/memory/{encoded}/experiences/upsert"),
                json=body,
                timeout=max(self._timeout_seconds, 5.0),
            )
            if resp.status_code != 200:
                return {"ok": False, "result": f"http_{resp.status_code}", "id": ""}
            data = resp.json()
            return data if isinstance(data, dict) else {"ok": False, "result": "bad_response", "id": ""}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] write_channel_experience failed (exc_type=%s)", type(exc).__name__)
            return {"ok": False, "result": "unavailable", "id": ""}

    async def write_owner_dm_memo(
        self,
        lanlan_name: str,
        *,
        idempotency_key: str,
        memo_text: str,
        language: Optional[str] = None,
    ) -> Dict[str, Any]:
        import json as _json

        encoded = self._encode_name(lanlan_name)
        clean_key = str(idempotency_key or "").strip()
        clean_memo = str(memo_text or "").strip()
        if not encoded or not clean_key.startswith("owner-dm-memo:") or not clean_memo:
            return {"ok": False, "status": "invalid_request"}
        body: Dict[str, Any] = {
            "input_history": _json.dumps(
                [{"type": "ai", "data": {"content": clean_memo}}],
                ensure_ascii=False,
            ),
            "idempotency_key": clean_key,
        }
        if language:
            body["language"] = str(language)
        try:
            resp = await self._client().post(
                self._url(f"/cache/{encoded}"),
                json=body,
                timeout=max(self._timeout_seconds, 5.0),
            )
            if resp.status_code != 200:
                return {"ok": False, "status": f"http_{resp.status_code}"}
            data = resp.json()
            if isinstance(data, dict) and data.get("status") == "cached":
                return {"ok": True, **data}
            return {"ok": False, **(data if isinstance(data, dict) else {"status": "error"})}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] write_owner_dm_memo failed (exc_type=%s)", type(exc).__name__)
            return {"ok": False, "status": "unavailable"}

    async def extract_owner_dm_facts(
        self,
        lanlan_name: str,
        *,
        lossless: bool = False,
        platform: str,
        sender_id: str,
        messages: Sequence[str],
        message_provenance: Optional[Sequence[Dict[str, Any]]] = None,
        language: Optional[str] = None,
    ) -> Dict[str, Any]:
        encoded = self._encode_name(lanlan_name)
        raw_prov = list(message_provenance) if message_provenance is not None else None
        clean_msgs: list[str] = []
        clean_prov: list[Dict[str, Any]] = []
        for idx, m in enumerate(messages or ()):
            if len(clean_msgs) >= 40:
                break
            if isinstance(m, str) and m.strip():
                clean_msgs.append(m.strip())
                if raw_prov is not None:
                    entry = raw_prov[idx] if idx < len(raw_prov) and isinstance(raw_prov[idx], dict) else {}
                    clean_prov.append(entry)
        if not encoded or not platform or not sender_id or not clean_msgs:
            return {"ok": False, "processed": 0, "reason": "invalid_request"}
        body: Dict[str, Any] = {
            "platform": str(platform).strip().lower(),
            "sender_id": str(sender_id).strip(),
            "messages": clean_msgs,
        }
        if lossless:
            body["lossless"] = True
        if raw_prov is not None:
            body["message_provenance"] = clean_prov
        if language:
            body["language"] = str(language)
        try:
            resp = await self._client().post(
                self._url(f"/internal/memory/{encoded}/owner_dm_extract"),
                json=body,
                timeout=65.0,
            )
            if resp.status_code == 413 and lossless:
                try:
                    payload = resp.json()
                except ValueError:
                    payload = None
                detail = payload.get("detail") if isinstance(payload, dict) else None
                if isinstance(detail, dict) and detail.get("reason") == "fact_input_budget_exceeded":
                    return {"ok": False, "processed": 0, "reason": "fact_input_budget_exceeded",
                            "retry_message_count": detail.get("retry_message_count", 0)}
            if resp.status_code != 200:
                return {"ok": False, "processed": 0, "reason": f"http_{resp.status_code}"}
            data = resp.json()
            return data if isinstance(data, dict) else {"ok": False, "processed": 0, "reason": "bad_response"}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] extract_owner_dm_facts failed (exc_type=%s)", type(exc).__name__)
            return {"ok": False, "processed": 0, "reason": "unavailable"}

    async def ask_main_side_answer(
        self,
        lanlan_name: str,
        *,
        question: str,
        caller_label: str = "",
        language: Optional[str] = None,
    ) -> Dict[str, Any]:
        from config import MAIN_SERVER_PORT

        clean_name = str(lanlan_name or "").strip()
        clean_q = str(question or "").strip()
        if not clean_name or not clean_q:
            return {"ok": False, "answer": "", "reason": "invalid_request"}
        body: Dict[str, Any] = {
            "lanlan_name": clean_name,
            "question": clean_q,
            "caller_label": str(caller_label or "").strip(),
        }
        if language:
            body["language"] = str(language)
        try:
            resp = await self._client().post(
                f"http://127.0.0.1:{MAIN_SERVER_PORT}/internal/agent/side_answer",
                json=body,
                timeout=35.0,
            )
            if resp.status_code != 200:
                return {"ok": False, "answer": "", "reason": f"http_{resp.status_code}"}
            data = resp.json()
            return data if isinstance(data, dict) else {"ok": False, "answer": "", "reason": "bad_response"}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[MemoryBridge] ask_main_side_answer failed (exc_type=%s)", type(exc).__name__)
            return {"ok": False, "answer": "", "reason": "unavailable"}


class _HostLoopMessengerBridge:
    """Marshal messenger ZMQ bridge calls onto the host's owning event loop.

    In embedded-server deployments the plugin RPC router runs on a separate
    thread and event loop from the agent server. Executing ``ready_host()`` and
    ``ExternalChannelAdapter`` methods directly on the plugin loop binds
    ``_channel_runners`` tasks to that foreign loop, causing ``shutdown()`` on
    the agent loop to fail with ``attached to a different loop``.
    """

    def __init__(self, owner_loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        self._owner_loop = owner_loop

    async def _call_on_host_loop(
        self, method_name: str, from_plugin: str, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        from plugin.server.domain.errors import ServerDomainError

        owner_loop = self._owner_loop if self._owner_loop is not None else _host_owner_loop

        async def _invoke() -> Dict[str, Any]:
            if not nekopower_on() or (owner_loop is not None and _host_owner_loop is not owner_loop):
                raise ServerDomainError(
                    code="MESSENGER_BRIDGE_UNAVAILABLE",
                    message="Messenger channel bridge is unavailable",
                    status_code=503,
                )
            host = await ready_host()
            host._first_use()
            method = getattr(host.channel_adapter, method_name)
            return await method(from_plugin, payload)

        current_loop = asyncio.get_running_loop()
        if owner_loop is None or owner_loop is current_loop:
            return await _invoke()
        if owner_loop.is_closed() or not owner_loop.is_running():
            raise ServerDomainError(
                code="MESSENGER_BRIDGE_UNAVAILABLE",
                message="Messenger host event loop is not running",
                status_code=503,
            )
        coro = _invoke()
        try:
            future = asyncio.run_coroutine_threadsafe(coro, owner_loop)
        except Exception:
            coro.close()
            raise
        return await asyncio.wrap_future(future)

    async def handle_inbound(self, from_plugin: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._call_on_host_loop("handle_inbound", from_plugin, payload)

    async def pull_outbound(self, from_plugin: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._call_on_host_loop("pull_outbound", from_plugin, payload)

    async def ack_outbound(self, from_plugin: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._call_on_host_loop("ack_outbound", from_plugin, payload)


_host_owner_loop: Optional[asyncio.AbstractEventLoop] = None


_platform_restore_stopping = False


def mount_nekopower_host(change_token: Optional[Callable[[], Any]] = None) -> None:
    """Register this process with the NekoPower host. Cheap; safe to call twice."""
    global _unsubscribe, _host_owner_loop, _platform_restore_stopping
    _platform_restore_stopping = False
    try:
        _host_owner_loop = asyncio.get_running_loop()
    except RuntimeError:
        _host_owner_loop = None
    try:
        from nekopower.host import mount
        from nekopower.host.role_models import PluginModelSlots
        from plugin.server.messaging.handlers.messenger import (
            push_messenger_outbound,
            register_messenger_bridge,
        )

        from .nekopower_builtins import on_builtin_activity, provider

        async def _resolve_messenger_bridge() -> Any:
            if not nekopower_on():
                return None
            owner_loop = _host_owner_loop
            if owner_loop is not None and (owner_loop.is_closed() or not owner_loop.is_running()):
                return None
            return _HostLoopMessengerBridge(owner_loop)

        async def _default_messenger_lanlan() -> str:
            from utils.config_manager import get_config_manager

            try:
                _, her_name, *_rest = await get_config_manager().aget_character_data()
            except Exception as exc:  # noqa: BLE001 - degraded to no default character
                logger.warning(
                    "[Agent] reading default character for messenger failed (exc_type=%s)",
                    type(exc).__name__,
                )
                return ""
            return her_name.strip() if isinstance(her_name, str) else ""

        async def _owner_core_turn(**kwargs):
            from nekopower.host.platform_core_client import run_owner_core_turn
            return await run_owner_core_turn(**kwargs)

        from app.agent_server.platforms.catalog import builtin_platform_definitions

        mount.configure(
            platform_definitions=builtin_platform_definitions(),
            owner_core_turn=_owner_core_turn,
            enabled=nekopower_on,
            plugins_enabled=_plugins_enabled,
            change_token=change_token,
            builtins=provider,
            on_builtin_activity=on_builtin_activity,
            send_report=send_report,
            on_progress=_on_progress,
            on_commission=_on_commission_change,
            on_doing=_on_doing,
            on_milestone=_on_milestone,
            task_agent_meter=_count_task_agent_request,
            task_agent_token_meter=_record_task_agent_tokens,
            task_agent_quota_check=_check_task_agent_quota,
            # The slots of the model panel each preset's model is chosen from.
            model_slots=PluginModelSlots(),
            # What a task agent that found the browser, the keyboard and mouse or the plugins
            # switched off turns on, after the user said yes.
            capability_enabler=_HostCapabilityEnabler(),
            # HTTP bridge to memory_server (injected from L6 so nekopower/host
            # never imports memory or reads MEMORY_SERVER_PORT directly).
            memory_bridge=HttpMemoryBridge(),
            downlink_pusher=push_messenger_outbound,
            default_lanlan_provider=_default_messenger_lanlan,
        )
        register_messenger_bridge(resolver=_resolve_messenger_bridge)
        if _unsubscribe is None:
            # A plugin that starts, stops, reloads, is installed or removed
            # changes the capability list. The callback only sets a flag, so
            # it is fine that it runs on the plugin server's thread.
            from plugin.core.state import state as plugin_state

            _unsubscribe = plugin_state.bus_change_hub.subscribe("lifecycle", mount.notify_plugins_changed)
    except Exception as e:
        # Failing to register must not affect startup; dispatches then find nothing to do.
        logger.warning("[Agent] NekoPower host registration failed: %s", e)


# The host whose commissions ``hud`` has been filled from.
_filled_from: Any = None
# When building the host for ``restore_hud`` last failed (monotonic seconds).
_restore_failed_at: Optional[float] = None
# How long ``restore_hud`` leaves the host unbuilt after that failed. The
# task window asks every few seconds; each try would build the host again.
RESTORE_RETRY_SECONDS = 30.0
_restore_clock = time.monotonic


def peek_host() -> Any:
    """Return the host if anything has built it, else None. Builds nothing."""
    from nekopower.host import mount

    return mount.peek_host()


def notify_platform_enabled_changed() -> None:
    """Wake existing platform workers after the master gate changes; never build a host."""
    host = peek_host()
    if host is not None:
        host.platform_adapters.notify_enabled_changed()


# Stops of everything that found no host and are on their way to one (they
# look for the record first, which takes a moment), and the hosts whose
# hand-overs are held for them. Whoever builds the host meanwhile (a page
# that asks for the tasks, say) starts it with nothing handed over: started
# as usual, it would hand a session what an earlier process left for it, and
# that would be a turn the stop comes too late for.
_stops_on_their_way = 0
_held_for_stops: list[Any] = []


def _hold_for_stops(host: Any) -> None:
    """Hold a host's hand-overs for the stops that are on their way to it; once per host, nothing awaited."""
    if _stops_on_their_way and not any(held is host for held in _held_for_stops):
        host.wakes.hold()
        _held_for_stops.append(host)


def _stop_arrived() -> None:
    """One of those stops is through: with the last of them, what was held for them goes on."""
    global _stops_on_their_way
    _stops_on_their_way -= 1
    if _stops_on_their_way <= 0:
        _stops_on_their_way = 0
        held, _held_for_stops[:] = list(_held_for_stops), []
        for host in held:
            host.wakes.release()


async def restore_platform_connections() -> None:
    """Opt-in startup work, scheduled after the master switch's saved intent replay.

    Read settings off-loop before building the otherwise lazy host. Merely
    visiting a console page must not reconnect an adapter explicitly stopped.
    """
    if _platform_restore_stopping or not nekopower_on():
        return
    try:
        from app.agent_server.platforms.catalog import configured_platform_ids
        from nekopower.host.paths import data_root

        existing_host = peek_host()
        generations = existing_host.platform_adapters.lifecycle_generations() if existing_host is not None else None
        adapter_ids = await configured_platform_ids(lambda: data_root() / "nekopower")
        if not adapter_ids:
            return
        if _platform_restore_stopping or not nekopower_on():
            return
        host = await ready_host()
        if not _platform_restore_stopping and nekopower_on():
            if existing_host is host:
                await host.platform_adapters.restore_connections(adapter_ids, generations=generations)
            elif existing_host is None:
                # The host may have been built and explicitly stopped during
                # either the settings probe or ready_host(). Fence against its
                # registration state, not the post-await lifecycle state.
                await host.platform_adapters.restore_connections(
                    adapter_ids, generations=host.platform_adapters.initial_lifecycle_generations())
    except Exception as exc:
        logger.warning("[Agent] Platform auto-connect restore failed (exc_type=%s)", type(exc).__name__)


async def ready_host() -> Any:
    """Return the host, building it on first use.

    The first time, what a previous process left under way (deferred plugin
    results, mostly) is taken into the HUD's view, reports that process did
    not get to send start going out, and deferred results get their time
    limits back.
    """
    global _filled_from, _host_owner_loop
    from nekopower.host import mount
    from nekopower.host.ledger import ACTIVE_STATUSES

    current_loop = asyncio.get_running_loop()
    if _host_owner_loop is None or _host_owner_loop.is_closed() or not _host_owner_loop.is_running():
        _host_owner_loop = current_loop

    host = mount.get_host()
    # Before anything is awaited, and before it is started below.
    _hold_for_stops(host)
    if _filled_from is not host:
        try:
            governance = getattr(host, "governance", None)
            if governance is not None and callable(getattr(governance, "set_hooks", None)):
                governance.set_hooks(
                    on_approval_opened=_on_governance_approval_opened,
                    on_approval_closed=_on_governance_approval_closed,
                )
            for commission in await host.ledger.select(statuses=ACTIVE_STATUSES, oldest_first=True):
                if hud.get(commission.id) is None:
                    hud.update(commission)
                task = hud._tasks.get(commission.id) if commission.parent_id is None else None
                if task is not None and task.get("type") == "task_agent" and task.get("familiar") is None:
                    # (A page that asks for the tasks before any of them changes shows who works on
                    # each. A reading that fails is none: it stops nothing here, and the task is
                    # read anew the next time this runs or the task changes.)
                    task["familiar"] = await _familiar_of(commission.id)
                if task is not None and task.get("type") == "task_agent":
                    # The milestone its task agent reported before this process came.
                    await _restore_milestone(task)
            host.start()
            # The timer of a deferred result went with the process that set
            # it. Without this a page that only reads the tasks would show
            # one as running for good: what is overdue fails now, the rest
            # is timed again.
            await host.brain.expire_deferred()
        except Exception as e:
            # Not marked as done: the next call tries again.
            logger.warning("[Agent] reading the commissions under way failed: %s", e)
        else:
            _filled_from = host
    return host


async def restore_hud() -> None:
    """Take what an earlier process left under way into the HUD's view, if there is anything to read.

    The HUD is filled when the host is first used. A page that asks for the
    tasks before that (right after a restart, with a deferred plugin result
    still on record) would be shown none, and could not stop one. Returns at
    once when the host is up, when NekoPower is off, or when there is no
    ledger file: nothing is built for an empty record.
    """
    host = peek_host()
    if host is not None and _filled_from is host:
        if _familiar_unread:
            # Nothing is built or restored a second time: only what could not be read is read.
            await _read_familiars_again()
        return
    if not nekopower_on():
        return
    global _restore_failed_at
    if _restore_failed_at is not None and _restore_clock() - _restore_failed_at < RESTORE_RETRY_SECONDS:
        return
    if host is None and not await ledger_exists():
        return
    try:
        await ready_host()
    except Exception:
        # The pages that call this only read what is in memory; a host that
        # cannot be built must not turn them into errors.
        _restore_failed_at = _restore_clock()
        logger.warning("[Agent] building the host to restore the HUD failed", exc_info=True)
    else:
        # ``ready_host`` keeps a failure to read the ledger to itself and
        # leaves the HUD unfilled; that waits as well.
        _restore_failed_at = None if _filled_from is peek_host() else _restore_clock()


async def ledger_exists() -> bool:
    """Whether a ledger file is there to read, without building the host."""
    from nekopower.host import mount

    try:
        return await asyncio.to_thread(lambda: mount.ledger_path().exists())
    except Exception as exc:
        logger.warning("[Agent] looking for the ledger file failed (exc_type=%s)", type(exc).__name__)
        return False


async def stop_everything(reason: str = "Cancelled by user") -> int:
    """Stop every commission that is under way. Returns how many were stopped."""
    global _stops_on_their_way

    host = peek_host()
    held = None
    # Said before anything is awaited: see ``_stops_on_their_way``.
    on_its_way = host is None
    if on_its_way:
        _stops_on_their_way += 1
    # Whatever ends this, a cancel while the host is made ready included:
    # what was held is let go again, once. Left held, nothing would be
    # handed to a session for as long as the process lasts.
    try:
        if host is None:
            # Nothing has used the host in this process, yet an earlier process
            # may have left a deferred result under way. That is stopped too,
            # whether or not NekoPower is on by now.
            if not await ledger_exists():
                return 0
            try:
                # Held before it is made ready: making it ready starts what an
                # earlier process left to be handed to sessions, and a note
                # handed over then would start a turn this stop comes too late
                # for.
                from nekopower.host import mount

                built = mount.get_host()
                built.wakes.hold()
                held = built
                host = await ready_host()
            except Exception as e:
                logger.warning("[Agent] opening the ledger to stop what is under way failed: %s", e)
                return 0
        return await _stop_everything(host, reason)
    finally:
        if held is not None:
            held.wakes.release()
        if on_its_way:
            _stop_arrived()


async def _stop_everything(host: Any, reason: str) -> int:
    from nekopower.host.ledger import ACTIVE_STATUSES

    # A dispatch still in its first round has no commission yet and would be
    # missed below; it is told not to file one.
    host.brain.drop_pending_dispatches()
    # Likewise a note one task agent session wrote to another that was not
    # handed over yet: handed over after the stop, it would start a turn.
    # Dropped now, and none is handed over while the commissions are being
    # stopped; what one of them wrote meanwhile is dropped at the end. (A
    # time a task agent set for itself goes with its commission below.)
    async with host.stopping_everything():
        to_stop = [
            commission
            for commission in await host.ledger.select(statuses=ACTIVE_STATUSES)
            # A child is stopped along with its parent. A blocked one has ended
            # as far as work goes; it only waits to be taken up again.
            if commission.parent_id is None and commission.status != "blocked"
        ]
        # All at once: a plugin that is slow to take its cancel must not keep the
        # other commissions at work until it has answered.
        outcomes = await asyncio.gather(
            *(host.abort(commission.id, reason=reason) for commission in to_stop), return_exceptions=True
        )
    stopped = 0
    for commission, outcome in zip(to_stop, outcomes):
        if isinstance(outcome, BaseException):
            logger.warning("[Agent] stopping commission %s failed: %s", commission.id, outcome)
        else:
            stopped += 1
    return stopped


async def shutdown_nekopower_host() -> None:
    """Stop the NekoPower host if anything ever started it.

    Waits ``HOST_SHUTDOWN_BUDGET_SECONDS`` at most. The host's steps go on
    after that until the process exits; see the setting for why that is safe.
    """
    global _unsubscribe, _filled_from, _restore_failed_at, _host_owner_loop, _platform_restore_stopping
    # Pending startup I/O must not build a new host after shutdown begins.
    _platform_restore_stopping = True
    from config.nekopower_settings import HOST_SHUTDOWN_BUDGET_SECONDS

    unsubscribe, _unsubscribe = _unsubscribe, None
    if unsubscribe is not None:
        try:
            unsubscribe()
        except Exception as e:
            logger.debug("[Agent] NekoPower lifecycle unsubscribe failed: %s", e)
    try:
        from plugin.server.messaging.handlers.messenger import register_messenger_bridge

        register_messenger_bridge(None)
    except Exception as e:
        logger.debug("[Agent] clearing messenger bridge registration failed: %s", e)
    try:
        from nekopower.host import mount

        # A task of its own, kept referenced until it is done and not among
        # the tasks this process cancels while it stops: the steps finish
        # even when this stops waiting for them.
        steps = asyncio.ensure_future(mount.shutdown_host())
        _lingering.add(steps)
        steps.add_done_callback(_lingering.discard)
        await asyncio.wait_for(asyncio.shield(steps), HOST_SHUTDOWN_BUDGET_SECONDS)
    except asyncio.TimeoutError:
        logger.warning(
            "[Agent] NekoPower host still shutting down after %.1fs; going on", HOST_SHUTDOWN_BUDGET_SECONDS
        )
    except Exception as e:
        logger.warning("[Agent] NekoPower host shutdown error: %s", e)
    _filled_from = None
    _restore_failed_at = None
    _host_owner_loop = None
    hud.clear()
    _asked.clear()
    _familiar_unread.clear()


_lingering: "set[asyncio.Future[Any]]" = set()
