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

"""Callbacks the host injects into the runtime.

Some tools cannot be carried out inside the runtime: asking the user, filing a
report, storing a lesson, searching the web and starting further task agents all
belong to the host. The runtime defines those tools and executes them through
the callbacks below. A tool whose callback is missing is not offered to the
model at all.

Every callback has the same shape::

    async def callback(session_id: str, payload: dict) -> dict | None

``payload`` and the returned dict are plain JSON, because the subprocess shell
forwards them over a pipe. Raising an exception makes the tool call fail with
the exception text as its error. A callback may take as long as it needs (a
user may answer hours later); it is cancelled when the run is aborted.

Callbacks, their payload and their result:

``decide_permission``
    Asked before a built-in tool acts. Payload::

        {"tool": str, "category": str, "path": str | None, "command": str | None,
         "cwd": str | None, "workdir": str, "default": "allow" | "ask"}

    ``category`` is one of ``nekopower.runtime.permissions.CATEGORIES`` and
    ``default`` is what ``default_permission_decision`` returns for the request.
    ``workdir`` is the session's working directory. ``cwd`` is set for commands
    only: the directory the command runs in, which differs from ``workdir``
    when the call asks for another one.
    Result: ``{"allow": bool, "reason": str | None}``. Without this callback
    the default decision applies and ``ask`` is refused, since nobody can be
    asked.

    The dsh runtime (``nekopower.dsh``) makes three more kinds of request, for
    tools the built-in runtime never asks about. All carry
    ``{"tool": str, "category": ..., "arguments": dict, "workdir": str,
    "default": "allow"}``:

    * ``category`` ``"gateway"`` (``permissions.GATEWAY_CALL_CATEGORY``): a
      tool of the host's gateway is about to
      be called (``tool`` is its name there, ``arguments`` what it is called
      with). dsh ends such a call after a minute, so a host that has to ask
      the user for it asks now, before the call, and does not ask again
      when the call arrives.
    * ``category`` ``"host_tool"`` (``permissions.HOST_TOOL_CALL_CATEGORY``):
      one of the host's own tools is about to be called (``tool`` is its
      name, ``web_search``), for the same reason: what the host would ask
      the user in that tool's callback it asks now, and not again there.
    * ``category`` ``"other"``: a tool this runtime does not know, which a
      dsh plugin brought.

``ask_user``  (tool ``ask_user_question``)
    Payload: ``{"questions": [{"id", "question", "header"?, "options"?,
    "multi_select"?}, ...]}`` exactly as the model wrote them. Result:
    ``{"answers": [{"id": str, "selected": [str, ...], "custom": str?}, ...]}``.
    An item with empty ``selected`` and no ``custom`` means the user skipped it.

``report``  (tool ``report``)
    Payload: ``{"status": "progress" | "waiting" | "ready" | "blocked" |
    "failed", "summary": str, "details": str | None, "delivery": "proactive" |
    "passive" | "silent" | None}``. Result: ``None`` or ``{"message": str}``,
    a note returned to the model. The runtime also emits a ``report`` event.

``note_lesson``  (tool ``note_lesson``)
    Payload: ``{"title": str, "content": str, "category": "feedback" |
    "lesson" | "reflection" | "reference" | "progress", "scope": "project" |
    "global", "confidence": "verified" | "observed" | "inferred",
    "evidence": [str, ...]}`` (paths as the model wrote them, possibly
    none; the host looks for the files). Result: ``None`` or ``{"message":
    str}``, which says what became of the lesson: kept, already there, not
    in effect yet, or refused.

``web_search``  (tool ``web_search``)
    Payload: ``{"queries": [str, ...]}`` (1 to 10, already de-duplicated).
    Result: ``{"results": [{"query": str, "answer": str?, "sources": [{"url":
    str, "title": str?, "snippet": str?, "published_at": str?}, ...]}, ...]}``
    with one entry per query, in order. The runtime merges and formats them.

``subagent_start``  (tool ``subagent``)
    Payload: ``{"description": str, "prompt": str, "name": str | None, "cwd":
    str | None}``. Result: ``{"name": str}``, the name the child is addressed
    by. The call returns once the child is registered, not when it finishes;
    the child's result reaches this session later as a ``follow_up`` or
    ``steer`` command.

``subagent_list``  (tool ``list_agents``)
    Payload: ``{}``. Result: ``{"agents": [{"name": str, "status": str,
    "description": str?}, ...]}``, the root first.

``subagent_send``  (tool ``send_message``)
    Payload: ``{"agent": str, "message": str}``. Result: ``None``.

``subagent_interrupt``  (tool ``interrupt_agent``)
    Payload: ``{"agent": str}``. Result: ``None``.

The four ``subagent_*`` callbacks are offered together or not at all.
``subagent`` is a tool of the session; the other three are reached through
``more_tools`` (the group ``agents``). No tool waits for a child: its result
reaches the session as said above, and starts its next run when it is idle.

``partner_start``  (tool ``hand_to_partner``)
    Payload: ``{"partner": str, "description": str, "prompt": str,
    "changes_files": bool, "tool_call_id": str?}``. Result: ``{"name": str,
    "message": str}``: the child is one as ``subagent_start`` starts, in the
    runtime of a partner the user registered for the session. Offered only
    to a session that has partners and is handed no gateway
    (``TaskAgentSpec.partners``); one that is reaches the same through it.
    A part that is not handed over raises with the reason.

``session_list``  (tool ``list_sessions``)
    Payload: ``{"query": str | None, "project": str | None, "page": int}``.
    Result: ``{"text": str}``, the rows as the model reads them. The host
    looks through its own record of sessions; no model is asked.

``session_read``  (tool ``read_session``)
    Payload: ``{"session": str, "what": "results" | "search" | "read",
    "query": str | None, "at": int | None}``. Result: ``{"text": str}``:
    what that session left, within the host's caps and framed by it as
    another session's record.

``session_send``  (tool ``message_session``)
    Payload: ``{"to": str, "message": str, "notify_when_done": bool}``.
    Result: ``{"message": str}``, what the model is told: that the note is
    queued. The host hands it over later, framed. A note that is not sent
    (no such session, too many, too long) raises with the reason.

``wake_schedule``  (tool ``schedule_wake``)
    Payload: ``{"delay_seconds": int, "note": str}``. Result: ``{"message":
    str}``: when the session is woken. The host starts it again then.

``session_ask``  (tool ``ask_session``)
    Payload: ``{"session": str, "question": str}``. Result: ``{"message":
    str}``: that the question is asked. A copy of the other session's
    conversation answers it, and the answer comes back later, framed by
    the host, as a message. A question that is not asked raises with the
    reason.

Each of these five is there when its callback is, reached through
``more_tools`` (the group ``sessions``).

``hand_over``  (tool ``hand_over``)
    Payload: ``{"to": str | None, "preset": str | None, "description": str,
    "brief": str}``. Result: ``{"message": str}``: who has the commission
    now. The host moves the commission to that session once the run that
    called this is over; the session that called it is free again. For the
    leader of a project only: the host withholds the tool from every other
    session. A commission that is not handed over (no such member, a
    preset that cannot be used, the user did not allow another task agent
    that writes) raises with the reason.

``start_team``  (tool ``start_team``)
    Payload: ``{"parts": [{"name": str | None, "preset": str | None,
    "description": str, "brief": str}], "inspect": bool}``. Result:
    ``{"message": str, "started": [str]}``: the task agents that were
    started, by the names the session waits for them with. Not always one
    for each part: one for which no directory of its own could be made is
    not started, and ``message`` names it. The
    session that called it keeps the commission. For the leader of a
    project only, as ``hand_over``. A team that is not started (the user
    did not allow task agents that write, nowhere for them to write side by
    side, too many at work) raises with the reason.

``staff``  (tool ``more_tools``, the group ``staff``)
    Payload: ``{"tool": str, "arguments": dict}``: one of the tools of the
    group (``ON_DEMAND_GROUPS`` of ``prompts_nekopower_tools.py``) and what
    it was called with, as the model wrote it. Result: ``{"message":
    str}``, what the model is told came of it. What is not done (not for
    this session, no such member, the user declined) raises with the
    reason. ``more_tools`` is offered when a session has any tool that is
    reached through it: of this group, of the two above, or of the runtime's
    own (the goal tools, which need no callback).

``plugins``  (tool ``more_tools``, the group ``plugins``)
    Payload and result as ``staff``: one of the tools of the group, which
    reach the plugin workbench for the plugins the session's project
    writes (``nekopower.host.plugin_dev``). What is refused (not a plugin
    of this project, the user declined) raises with the reason.

``budget``  (no tool)
    Asked before every model request of a run, between two steps: whether
    what the session works on may use more. Payload: ``{}``. Result:
    ``{}`` to go on; ``{"notice": str}`` to go on with that text said to the
    model in front of the request; ``{"stop": true}`` to end the run without
    the request. The host answers at once while there is room. When there is
    none it may ask the user first, and the request waits for as long as
    that takes. Without this callback nothing is asked. A callback that
    fails does not hold the request up.

``refresh_space_brief``  (no tool)
    Asked after in-turn compaction so the renewed system snapshot picks up
    the latest space rules and indexes and learns whether post-compaction
    file re-reads are permitted. Supports three request payloads:

    - ``{}`` (refresh): Result is
      ``{"instructions"?: str, "instructions_encoded"?: bool,
      "workspace_brief_unavailable"?: bool, "ack_token"?: str,
      "space_root"?: str, "reread_managed_allowed"?: bool,
      "reread_workdir_allowed"?: bool, "reread_outside_allowed"?: bool,
      "reread_filter_supported"?: bool}``. ``reread_managed_allowed`` gates
      all compaction re-reads; ``reread_workdir_allowed`` permits re-reading
      files inside the working directory and ``space_root``;
      ``reread_outside_allowed`` permits re-reading files outside both. When
      omitted, a managed host (offering ``decide_permission`` or
      ``execution_action``) fails closed with all three treated as ``False``;
      an unmanaged standalone host defaults ``reread_managed_allowed`` and
      ``reread_workdir_allowed`` to ``True`` and ``reread_outside_allowed``
      to ``False``. ``reread_filter_supported: true`` advertises that the
      host implements per-path authorization via ``filter_reread_paths``.
    - ``{"ack_token": str}`` (acknowledge): Sent only after the renewed
      system snapshot containing the refreshed instructions has been written
      to disk so the host advances delivered space marks only once persisted.
    - ``{"filter_reread_paths": [str, ...]}`` (filter): Asked before reading
      candidates when ``reread_filter_supported`` is true or the host is
      managed. Result is ``{"allowed_paths": [str, ...],
      "reread_managed_allowed"?: bool, "reread_workdir_allowed"?: bool,
      "reread_outside_allowed"?: bool}``; if a host advertising
      ``reread_filter_supported`` does not return ``allowed_paths``, the
      runtime fails closed and skips re-reads.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from typing import Any, Protocol

HostCallback = Callable[[str, dict[str, Any]], Awaitable["dict[str, Any] | None"]]

SUBAGENT_CALLS: tuple[str, ...] = (
    "subagent_start",
    "subagent_list",
    "subagent_send",
    "subagent_interrupt",
)

# Reaching other sessions, being woken, and scheduled cron jobs; each has a tool of its own.
SESSION_CALLS: tuple[str, ...] = (
    "session_list",
    "session_read",
    "session_send",
    "wake_schedule",
    "session_ask",
    "session_cron",
)

HOST_CALLS: tuple[str, ...] = (
    "execution_action",
    "native_execution_action",
    "decide_permission",
    "ask_user",
    "report",
    "note_lesson",
    "web_search",
    *SUBAGENT_CALLS,
    *SESSION_CALLS,
    "partner_start",
    "hand_over",
    "start_team",
    "staff",
    "plugins",
    "budget",
    "task_control_begin",
    "refresh_space_brief",
    "plan_approval",
    "goal_evaluate",
)


class HostCallError(RuntimeError):
    """A host callback failed or is not available."""


class HostBridge(Protocol):
    """What the runtime needs from the host; see the module docstring."""

    @property
    def capabilities(self) -> frozenset[str]:
        """Return the names from ``HOST_CALLS`` this host can serve."""

    async def call(self, session_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Run one callback and return its result (an empty dict for ``None``)."""


@dataclass(slots=True)
class HostCallbacks:
    """In-process ``HostBridge`` built from plain async callables."""

    decide_permission: HostCallback | None = None
    ask_user: HostCallback | None = None
    report: HostCallback | None = None
    note_lesson: HostCallback | None = None
    web_search: HostCallback | None = None
    subagent_start: HostCallback | None = None
    subagent_list: HostCallback | None = None
    subagent_send: HostCallback | None = None
    subagent_interrupt: HostCallback | None = None
    session_list: HostCallback | None = None
    session_read: HostCallback | None = None
    session_send: HostCallback | None = None
    wake_schedule: HostCallback | None = None
    session_ask: HostCallback | None = None
    session_cron: HostCallback | None = None
    partner_start: HostCallback | None = None
    hand_over: HostCallback | None = None
    start_team: HostCallback | None = None
    staff: HostCallback | None = None
    plugins: HostCallback | None = None
    budget: HostCallback | None = None
    execution_action: HostCallback | None = None
    native_execution_action: HostCallback | None = None
    task_control_begin: HostCallback | None = None
    refresh_space_brief: HostCallback | None = None
    plan_approval: HostCallback | None = None
    goal_evaluate: HostCallback | None = None

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset(
            item.name for item in fields(self) if getattr(self, item.name) is not None
        )

    async def call(self, session_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        callback = getattr(self, name, None) if name in HOST_CALLS else None
        if callback is None:
            raise HostCallError(f"host callback {name!r} is not available")
        result = await callback(session_id, payload)
        return dict(result) if result else {}


class NoHost:
    """``HostBridge`` with no callbacks: every host-backed tool is withheld."""

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset()

    async def call(self, session_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        del session_id, payload
        raise HostCallError(f"host callback {name!r} is not available")


def offers_subagents(capabilities: frozenset[str]) -> bool:
    """Return whether the subagent tool group can be offered."""
    return all(name in capabilities for name in SUBAGENT_CALLS)
