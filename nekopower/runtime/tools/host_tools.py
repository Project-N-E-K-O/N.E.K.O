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

"""Tools carried out by the host: questions, reports, lessons, subagents, other sessions and wakes.

Each tool here is offered only when the host injected the callback it needs
(see ``nekopower.runtime.host``). Result texts of the dsh tools follow dsh
``packages/interaction/tool-ask-user`` and ``packages/subagent``.

The five tools that reach other sessions and set a wake (``list_sessions``,
``read_session``, ``message_session``, ``schedule_wake``, ``ask_session``)
hand back what the host worded: it is the host that knows the sessions,
counts what may be sent, and frames what another session left.

Not every tool built here is offered by its name. Those needed only now
and then are reached through ``more_tools``, by group
(``ON_DEMAND_GROUPS`` of ``prompts_nekopower_tools.py``): what looks after
the task agents a session started, what reaches other sessions, the goal
tools (which the runtime builds and hands in), what changes who works
on a project, and the plugins a project writes in the plugin workbench. Such a tool is the same tool it would be by name: built
from its definition, its arguments checked against it, carried out by the
same callback. Only where a model reads of it differs: one line of
``more_tools`` for its group, and the whole of it when the group is asked for.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from nekopower.runtime.host import offers_subagents
from nekopower.runtime.loop.tools import AgentTool, AgentToolResult
from nekopower.runtime.tools.base import (
    ToolCallInfo,
    ToolContext,
    ToolError,
    define_tool,
    run_cancellable,
    text_result,
)

_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
# report statuses that end the turn: the loop stops when every tool result of
# the batch asks for it, so the tool is meant to be called on its own.
TERMINAL_REPORT_STATUSES = frozenset({"waiting", "ready", "blocked", "failed"})


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _host_note(reply: dict[str, Any]) -> str:
    message = reply.get("message")
    return f" {message}" if isinstance(message, str) and message.strip() else ""


def normalize_cron_tool_args(args: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitize raw ``cron`` tool arguments so pre-clearance and real calls produce the same payload."""
    if not isinstance(args, Mapping):
        raise ValueError("cron arguments must be a mapping")
    action = str(args.get("action") or "").strip().lower()
    if action not in ("list", "create", "update", "delete"):
        raise ValueError("action must be one of: list, create, update, delete")
    payload: dict[str, Any] = {"action": action}
    for key in ("job_id", "name", "schedule", "prompt", "project", "delivery"):
        if key in args and args[key] is not None:
            payload[key] = str(args[key])
    for key in ("recurring", "enabled", "catch_up", "no_expiry"):
        if key in args and args[key] is not None:
            if not isinstance(args[key], bool):
                raise ValueError(f"{key} must be a boolean")
            payload[key] = args[key]
    return payload


def render_answers(
    reply: dict[str, Any],
    *,
    choice_question_ids: frozenset[str] | None = None,
) -> str:
    """Render the host's answers as compact JSON plus optional safety guidance."""
    from config.prompts import prompts_nekopower as texts
    from nekopower.runtime.prompt import wrap_system_reminder

    if reply.get("cancelled") is True:
        return texts.ASK_USER_NO_ANSWER_TEXT

    answers = []
    has_any_answer = False
    has_custom_on_choice = False
    for item in reply.get("answers") or []:
        if not isinstance(item, dict):
            continue
        qid = str(item.get("id", ""))
        selected = item.get("selected")
        selected_list = [str(label) for label in selected] if isinstance(selected, list) else []
        entry: dict[str, Any] = {
            "id": qid,
            "selected": selected_list,
        }
        custom = item.get("custom")
        if isinstance(custom, str) and custom:
            entry["custom"] = custom
            has_any_answer = True
            if choice_question_ids is not None and qid in choice_question_ids:
                has_custom_on_choice = True
        if selected_list:
            has_any_answer = True
        answers.append(entry)

    replied_in_chat = bool(reply.get("replied_in_chat"))
    if not has_any_answer and not replied_in_chat:
        return texts.ASK_USER_NO_ANSWER_TEXT

    payload: dict[str, Any] = {"answers": answers}
    if replied_in_chat:
        payload["replied_in_chat"] = True
    rendered = _compact(payload)
    reminders: list[str] = []
    if replied_in_chat:
        reminders.append(texts.ASK_USER_REPLIED_IN_CHAT_GUIDANCE)
    elif has_custom_on_choice:
        reminders.append(texts.ASK_USER_CUSTOM_ANSWER_GUIDANCE)
    if reminders:
        rendered = f"{rendered}\n\n{wrap_system_reminder(' '.join(reminders))}"
    return rendered


def build_host_tools(
    ctx: ToolContext,
    schemas: dict[str, dict[str, Any]],
    *,
    local: Mapping[str, Sequence[AgentTool]] | None = None,
    disabled: Iterable[str] = (),
    partners: bool = False,
) -> list[AgentTool]:
    """Build the tools the host carries out, and ``more_tools`` with the groups this session has.

    ``local`` is what the runtime itself puts into a group (the goal
    tools). ``disabled`` names what the session is opened without: a tool
    reached through ``more_tools`` is left out of its group by its own
    name, and a whole group by the group's. (A tool offered by name is
    left out by whoever takes this list, as every other tool is.)
    ``partners``: the session may ask in the partners registered for it with
    tools of their own (``TaskAgentSpec.partners``).
    """
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS as groups

    host = ctx.host
    capabilities = host.capabilities
    session_id = ctx.session_id
    tools: list[AgentTool] = []

    async def ask_host(name: str, payload: dict[str, Any], call: ToolCallInfo) -> dict[str, Any]:
        return await run_cancellable(host.call(session_id, name, payload), call)

    if "ask_user" in capabilities:

        async def ask_user_question(args: dict[str, Any], call: ToolCallInfo) -> str:
            from config.nekopower_settings import ASK_OPTION_PREVIEW_MAX_TOKENS
            from utils.tokenize import count_tokens, truncate_to_tokens

            questions = [dict(q) if isinstance(q, dict) else q for q in args["questions"]]
            if not questions:
                raise ToolError("questions must contain at least one question")
            seen_ids: set[str] = set()
            seen_texts: set[str] = set()
            choice_question_ids: set[str] = set()
            for idx, item in enumerate(questions):
                if not isinstance(item, dict):
                    raise ToolError(f"questions[{idx}] must be an object")
                qid = str(item.get("id") or "").strip()
                qtext = str(item.get("question") or "").strip()
                if not qid:
                    raise ToolError(f"questions[{idx}].id must be a non-empty string")
                if not qtext:
                    raise ToolError(f'question "{qid}" must have non-empty question text')
                if qid in seen_ids:
                    raise ToolError(f'duplicate question id "{qid}"')
                seen_ids.add(qid)
                norm_q = qtext.casefold()
                if norm_q in seen_texts:
                    raise ToolError(f'duplicate question text in "{qid}"')
                seen_texts.add(norm_q)
                options = item.get("options")
                if options is not None:
                    if not isinstance(options, list) or len(options) < 1:
                        raise ToolError(
                            f'question "{qid}" options must contain at least 1 choice when provided'
                        )
                    choice_question_ids.add(qid)
                    seen_labels: set[str] = set()
                    normalized_options: list[dict[str, Any]] = []
                    for opt_idx, opt in enumerate(options):
                        if not isinstance(opt, dict):
                            raise ToolError(f'question "{qid}" options[{opt_idx}] must be an object')
                        label = str(opt.get("label") or "").strip()
                        if not label:
                            raise ToolError(f'question "{qid}" options[{opt_idx}].label must be non-empty')
                        norm_label = label.casefold()
                        if norm_label in seen_labels:
                            raise ToolError(f'question "{qid}" has duplicate option label "{label}"')
                        seen_labels.add(norm_label)
                        norm_opt = dict(opt)
                        preview = norm_opt.get("preview")
                        if preview is not None:
                            preview_text = str(preview)
                            if count_tokens(preview_text) > ASK_OPTION_PREVIEW_MAX_TOKENS:
                                norm_opt["preview"] = truncate_to_tokens(
                                    preview_text, ASK_OPTION_PREVIEW_MAX_TOKENS
                                )
                            else:
                                norm_opt["preview"] = preview_text
                        normalized_options.append(norm_opt)
                    item["options"] = normalized_options
            active_jobs = len(ctx.jobs.running()) + (
                len(ctx.monitors.active_monitors()) if ctx.monitors is not None else 0
            )
            # (By the number of this call its end tells that it has the answer.)
            ask_payload: dict[str, Any] = {"questions": questions, "tool_call_id": call.id}
            if active_jobs > 0:
                ask_payload["active_jobs"] = active_jobs
            reply = await ask_host("ask_user", ask_payload, call)
            return render_answers(reply, choice_question_ids=frozenset(choice_question_ids))

        tools.append(define_tool(schemas["ask_user_question"], ask_user_question))

    if "report" in capabilities:

        async def report(args: dict[str, Any], call: ToolCallInfo) -> AgentToolResult:
            # As it says so, not as that goes through: the user may be asked first, and say more meanwhile.
            knew = ctx.knows() if ctx.knows is not None else None
            status = str(args["status"])
            summary = str(args["summary"]).strip()
            if not summary:
                raise ToolError("summary must be a non-empty string")
            # MULTI-12: when a terminal ready/blocked report is attempted while an
            # active goal exists, run the independent zero-tool stop evaluator first.
            goal = ctx.goals.current if ctx.goals is not None else None
            if (
                status in ("ready", "blocked")
                and goal is not None
                and goal.phase == "active"
                and "goal_evaluate" in capabilities
            ):
                from nekopower.runtime.tools.goal import evaluate_goal_stop

                feedback = await evaluate_goal_stop(
                    ctx,
                    goal,
                    proposed_action="complete" if status == "ready" else "blocked",
                    proposed_reason=summary,
                    call=call,
                )
                if feedback is not None:
                    return text_result(feedback, terminate=None)
            payload: dict[str, Any] = {
                "status": status,
                "summary": summary,
                "details": str(args["details"]) if args.get("details") else None,
                "delivery": str(args["delivery"]) if args.get("delivery") else None,
            }
            raw_artifacts = args.get("artifacts")
            if raw_artifacts is None:
                raw_artifacts = args.get("media")
            if isinstance(raw_artifacts, list):
                artifacts = [str(item).strip() for item in raw_artifacts if isinstance(item, str) and item.strip()]
                if artifacts:
                    payload["artifacts"] = artifacts
            if args.get("create_pr") is True:
                if not ctx.top_level or status != "ready":
                    raise ToolError("create_pr is only available in a top-level ready report")
                payload["create_pr"] = True
            told = dict(payload)
            if args.get("duty"):
                # What the session says it takes from now on: for the host,
                # which keeps the session's card. No part of the report itself.
                told["duty"] = str(args["duty"]).strip()
            said = payload if knew is None else {**payload, "given": knew}
            if status == "waiting":
                # Said first: the host answers once the question stands, and has taken back by then what the session did
                # not come to. That waits for the answer, and nothing sets it to work before.
                ctx.emit_report(said)
            reply = await ask_host("report", told, call)
            if status != "waiting":
                ctx.emit_report(said)
            terminal = status in TERMINAL_REPORT_STATUSES
            text = f"report delivered ({status}).{_host_note(reply)}"
            return text_result(text, terminate=True if terminal else None)

        schema = schemas["report"]
        if ctx.top_level:
            # A top-level session reports directly to the user (inline media
            # artifacts) and maintains its own card (`duty`); a child task agent
            # started by another task agent reports only back to its parent.
            from config.prompts.prompts_nekopower_tools import (
                REPORT_ARTIFACTS_PARAMETER,
                REPORT_DUTY_PARAMETER,
                REPORT_PR_PARAMETER,
            )

            parameters = dict(schema["parameters"])
            parameters["properties"] = {
                **parameters["properties"],
                "artifacts": REPORT_ARTIFACTS_PARAMETER,
                "duty": REPORT_DUTY_PARAMETER,
                "create_pr": REPORT_PR_PARAMETER,
            }
            schema = {**schema, "parameters": parameters}
        tools.append(define_tool(schema, report))

    if "note_lesson" in capabilities:

        async def note_lesson(args: dict[str, Any], call: ToolCallInfo) -> str:
            title = str(args.get("title") or "").strip()
            content = str(args.get("content") or "").strip()
            category = str(args["category"])
            forget = bool(args.get("forget"))
            raw_supersedes = args.get("supersedes")
            if isinstance(raw_supersedes, list):
                supersedes: Any = [str(item).strip() for item in raw_supersedes if str(item).strip()]
            elif isinstance(raw_supersedes, str) and raw_supersedes.strip():
                supersedes = raw_supersedes.strip()
            else:
                supersedes = None
            if category == "feedback" and (forget or supersedes):
                raise ToolError("forget and supersedes are not supported for category='feedback'")
            if forget and content:
                raise ToolError(
                    "omit content when forget=true; to replace an entry with corrected content, use supersedes without forget"
                )
            if not title or (not content and not forget):
                raise ToolError(
                    "title and content must be non-empty strings (content may be omitted only when forget=true)"
                )
            payload: dict[str, Any] = {
                "title": title,
                "content": content,
                "category": category,
                "scope": str(args.get("scope", "project")),
                # How it is known (required: a call without it is turned
                # down before it gets here), and the files that show it.
                # The host looks for the files and tells from both whether
                # the lesson takes effect; nothing else is checked here.
                "confidence": str(args["confidence"]),
                "evidence": [str(path) for path in args.get("evidence") or [] if str(path).strip()],
            }
            raw_topic = args.get("topic")
            if isinstance(raw_topic, str) and raw_topic.strip():
                payload["topic"] = raw_topic.strip()
            if supersedes:
                payload["supersedes"] = supersedes
            if forget:
                payload["forget"] = True
            reply = await ask_host("note_lesson", payload, call)
            return f"lesson submitted.{_host_note(reply)}"

        from config.prompts.prompts_nekopower_space import (
            NOTE_LESSON_FORGET_PARAMETER,
            NOTE_LESSON_SUPERSEDES_PARAMETER,
            NOTE_LESSON_TOPIC_PARAMETER,
        )

        note_schema = schemas["note_lesson"]
        note_params = dict(note_schema["parameters"])
        note_params["properties"] = {
            **note_params["properties"],
            "topic": NOTE_LESSON_TOPIC_PARAMETER,
            "supersedes": NOTE_LESSON_SUPERSEDES_PARAMETER,
            "forget": NOTE_LESSON_FORGET_PARAMETER,
        }
        note_params["required"] = [
            field for field in note_params.get("required", ()) if field != "content"
        ]
        note_schema = {**note_schema, "parameters": note_params}
        tools.append(define_tool(note_schema, note_lesson))

    hidden = set(disabled)
    # The tools reached through ``more_tools``, by group: built as the others
    # are, and carried out by that tool instead of being offered by name.
    carried: dict[str, dict[str, AgentTool]] = {}

    def on_demand(group: str, name: str, implementation: Any) -> None:
        if group in hidden or name in hidden:
            return
        schema = groups[group]["tools"][name]
        carried.setdefault(group, {})[name] = define_tool({"name": name, **schema}, implementation)

    if offers_subagents(capabilities):

        async def subagent(args: dict[str, Any], call: ToolCallInfo) -> str:
            name = args.get("name")
            if name is not None:
                name = str(name)
                if not _AGENT_NAME_RE.match(name) or name == "lead":
                    raise ToolError(
                        "invalid name: use lower-case letters, digits and hyphens, start with a "
                        'letter, at most 32 characters, and not "lead"'
                    )
            prompt = str(args["prompt"])
            if not prompt.strip():
                raise ToolError("prompt must be a non-empty string")
            payload: dict[str, Any] = {
                "description": str(args["description"]),
                "prompt": prompt,
                "name": name,
                "cwd": str(ctx.resolve(str(args["cwd"]))) if args.get("cwd") else None,
                # The call that starts it: what is put on record of it goes with that call.
                "tool_call_id": call.id,
            }
            if args.get("preset"):
                # Which preset it is started with; the host knows which there are.
                payload["preset"] = str(args["preset"]).strip()
            if args.get("fork") is True:
                payload["fork"] = True
            if ctx.plan is not None and ctx.plan.active:
                payload["plan_active"] = True
            reply = await ask_host("subagent_start", payload, call)
            started = reply.get("name")
            if not isinstance(started, str) or not started:
                raise ToolError("the host did not return a name for the subagent")
            return f"started subagent {started}"

        async def list_agents(args: dict[str, Any], call: ToolCallInfo) -> str:
            del args
            reply = await ask_host("subagent_list", {}, call)
            rows = []
            for agent in reply.get("agents") or []:
                if not isinstance(agent, dict) or not agent.get("name"):
                    continue
                row = f"{agent['name']} [{agent.get('status', 'unavailable')}]"
                description = agent.get("description")
                if isinstance(description, str) and description:
                    row += f" — {description}"
                rows.append(row)
            return "\n".join(rows) if rows else "(no agents)"

        async def send_message(args: dict[str, Any], call: ToolCallInfo) -> str:
            agent = str(args["agent"])
            message = str(args["message"])
            if not agent.strip() or not message.strip():
                raise ToolError("agent and message must be non-empty strings")
            await ask_host("subagent_send", {"agent": agent, "message": message}, call)
            return f"message delivered to agent {agent}"

        async def interrupt_agent(args: dict[str, Any], call: ToolCallInfo) -> str:
            agent = str(args["agent"])
            if not agent.strip():
                raise ToolError("agent must be a non-empty string")
            payload: dict[str, Any] = {"agent": agent}
            if args.get("graceful") is True:
                payload["graceful"] = True
            await ask_host("subagent_interrupt", payload, call)
            if payload.get("graceful"):
                return f"graceful wrap-up requested for agent {agent}"
            return f"interrupt requested for agent {agent}"

        tools.append(define_tool(schemas["subagent"], subagent))
        if "subagent" not in hidden or ("start_team" in capabilities and "start_team" not in hidden):
            # What looks after the task agents a session started is for one that starts them:
            # with ``subagent``, or as a team (a leader opened without ``subagent`` still has
            # its team to list, speak to and stop).
            on_demand("agents", "list_agents", list_agents)
            on_demand("agents", "send_message", send_message)
            on_demand("agents", "interrupt_agent", interrupt_agent)

    if partners and offers_subagents(capabilities) and "partner_start" in capabilities:
        from config.prompts.prompts_nekopower_partners import (
            PARTNER_MESSAGE_TOOL,
            PARTNER_STOP_TOOL,
            PARTNER_TOOL,
            PARTNER_TOOL_SCHEMAS,
        )

        async def hand_to_partner(args: dict[str, Any], call: ToolCallInfo) -> str:
            reply = await ask_host("partner_start", {
                "partner": str(args["partner"]), "description": str(args["description"]), "prompt": str(args["prompt"]),
                "changes_files": args.get("changes_files") is True, "tool_call_id": call.id,
            }, call)
            return said(reply, "message")

        async def message_partner(args: dict[str, Any], call: ToolCallInfo) -> str:
            agent, message = str(args["agent"]).strip(), str(args["message"])
            if not agent or not message.strip():
                raise ToolError("agent and message must be non-empty strings")
            await ask_host("subagent_send", {"agent": agent, "message": message}, call)
            return f"message delivered to {agent}"

        async def stop_partner(args: dict[str, Any], call: ToolCallInfo) -> str:
            agent = str(args["agent"]).strip()
            if not agent:
                raise ToolError("agent must be a non-empty string")
            await ask_host("subagent_interrupt", {"agent": agent}, call)
            return f"{agent} is stopped"

        tools.extend(
            define_tool(PARTNER_TOOL_SCHEMAS[name], carried_out)
            for name, carried_out in (
                (PARTNER_TOOL, hand_to_partner), (PARTNER_MESSAGE_TOOL, message_partner), (PARTNER_STOP_TOOL, stop_partner),
            )
        )

    def said(reply: dict[str, Any], key: str) -> str:
        text = reply.get(key)
        if not isinstance(text, str) or not text.strip():
            raise ToolError("the host returned nothing")
        return text

    if "session_list" in capabilities:

        async def list_sessions(args: dict[str, Any], call: ToolCallInfo) -> str:
            page = int(args.get("page", 1))
            if page < 1:
                raise ToolError("page must be 1 or more")
            payload = {
                "query": str(args["query"]).strip() if args.get("query") else None,
                "project": str(args["project"]).strip() if args.get("project") else None,
                "page": page,
            }
            return said(await ask_host("session_list", payload, call), "text")

        on_demand("sessions", "list_sessions", list_sessions)

    if "session_read" in capabilities:

        async def read_session(args: dict[str, Any], call: ToolCallInfo) -> str:
            session = str(args["session"]).strip()
            if not session:
                raise ToolError("session must be a non-empty string")
            what = str(args.get("what", "results"))
            query = str(args["query"]).strip() if args.get("query") else None
            if what == "search" and not query:
                raise ToolError('what="search" needs query: the words to look for')
            at = args.get("at")
            if at is not None and int(at) < 1:
                raise ToolError("at must be a position: 1 or more")
            payload = {"session": session, "what": what, "query": query, "at": int(at) if at is not None else None}
            return said(await ask_host("session_read", payload, call), "text")

        on_demand("sessions", "read_session", read_session)

    if "session_send" in capabilities:

        async def message_session(args: dict[str, Any], call: ToolCallInfo) -> str:
            to = str(args["to"]).strip()
            message = str(args["message"])
            if not to or not message.strip():
                raise ToolError("to and message must be non-empty strings")
            payload = {"to": to, "message": message, "notify_when_done": bool(args.get("notify_when_done", False))}
            return said(await ask_host("session_send", payload, call), "message")

        on_demand("sessions", "message_session", message_session)

    if "wake_schedule" in capabilities:

        async def schedule_wake(args: dict[str, Any], call: ToolCallInfo) -> str:
            note = str(args["note"]).strip()
            if not note:
                raise ToolError("note must say what to look at when you wake")
            delay = int(args["delay_seconds"])
            if delay < 1:
                raise ToolError("delay_seconds must be a positive number of seconds")
            return said(await ask_host("wake_schedule", {"delay_seconds": delay, "note": note}, call), "message")

        on_demand("sessions", "schedule_wake", schedule_wake)

    if "session_ask" in capabilities:

        async def ask_session(args: dict[str, Any], call: ToolCallInfo) -> str:
            session = str(args["session"]).strip()
            question = str(args["question"])
            if not session or not question.strip():
                raise ToolError("session and question must be non-empty strings")
            # (With the call that asks: what is put on record of who answers goes with that call.)
            payload = {"session": session, "question": question, "tool_call_id": call.id}
            return said(await ask_host("session_ask", payload, call), "message")

        on_demand("sessions", "ask_session", ask_session)

    if "session_cron" in capabilities:

        async def cron(args: dict[str, Any], call: ToolCallInfo) -> str:
            try:
                payload = normalize_cron_tool_args(args)
            except ValueError as exc:
                raise ToolError(str(exc)) from None
            return said(await ask_host("session_cron", payload, call), "message")

        on_demand("sessions", "cron", cron)

    if "hand_over" in capabilities:

        async def hand_over(args: dict[str, Any], call: ToolCallInfo) -> str:
            brief = str(args.get("brief") or "")
            if not brief.strip():
                raise ToolError("brief must be a non-empty string")
            payload = {
                "to": str(args["to"]).strip() if args.get("to") else None,
                "preset": str(args["preset"]).strip() if args.get("preset") else None,
                "description": str(args.get("description") or ""),
                "brief": brief,
            }
            return said(await ask_host("hand_over", payload, call), "message")

        tools.append(define_tool(schemas["hand_over"], hand_over))

    if "start_team" in capabilities:

        async def start_team(args: dict[str, Any], call: ToolCallInfo) -> str:
            parts = args.get("parts")
            if not isinstance(parts, list) or not parts:
                raise ToolError("parts must be a non-empty list")
            wanted = []
            for part in parts:
                if not isinstance(part, dict) or not str(part.get("brief") or "").strip():
                    raise ToolError("every part needs a non-empty brief")
                wanted.append(
                    {
                        "name": str(part["name"]).strip() if part.get("name") else None,
                        "preset": str(part["preset"]).strip() if part.get("preset") else None,
                        "description": str(part.get("description") or ""),
                        "brief": str(part["brief"]),
                    }
                )
            # The call that starts them: what is put on record of each goes with that call.
            payload = {"parts": wanted, "inspect": args.get("inspect") is True, "tool_call_id": call.id}
            if ctx.tasks is not None and not ctx.tasks.shared:
                # Require any deferred private-board clear or epoch reconciliation to finish
                # before spawning teammates, then promote the board to shared mode BEFORE the
                # host spawns the first member so even a partial-start exception or cancellation
                # cannot leave the leader able to wipe tasks written by already-started members.
                await asyncio.to_thread(ctx.tasks.ensure_ready_for_shared)
                ctx.tasks.set_shared(True)
            result = await ask_host("start_team", payload, call)
            return said(result, "message")

        tools.append(define_tool(schemas["start_team"], start_team))

    if "staff" in capabilities:
        # Who works on a project: the host carries each one out, by its name in the group.

        def staff(name: str) -> Any:
            async def carry_out(args: dict[str, Any], call: ToolCallInfo) -> str:
                return said(await ask_host("staff", {"tool": name, "arguments": dict(args)}, call), "message")

            return carry_out

        for name in groups["staff"]["tools"]:
            on_demand("staff", name, staff(name))

    if "plugins" in capabilities:
        # The plugins a project writes in the plugin workbench: the host carries each one out.

        def plugin_tool(name: str) -> Any:
            async def carry_out(args: dict[str, Any], call: ToolCallInfo) -> str:
                return said(await ask_host("plugins", {"tool": name, "arguments": dict(args)}, call), "message")

            return carry_out

        for name in groups["plugins"]["tools"]:
            on_demand("plugins", name, plugin_tool(name))

    for group, built in (local or {}).items():
        # The runtime's own (the goal tools): built where the session is, carried out here.
        for tool in built:
            if group not in hidden and tool.name not in hidden:
                carried.setdefault(group, {})[tool.name] = tool

    # In the order the groups are written down in, whichever was built first.
    carried = {name: carried[name] for name in groups if carried.get(name)}
    if carried and "more_tools" in schemas:

        async def more_tools(args: dict[str, Any], call: ToolCallInfo) -> AgentToolResult | str:
            wanted = str(args.get("tool") or "").strip()
            if not wanted:
                group = str(args.get("group") or "").strip()
                if group not in carried:
                    raise ToolError(f"no group {group!r}; the groups are: {', '.join(carried)}")
                return group_text(group, groups[group]["guidance"], carried[group])
            owner = next((name for name, held in carried.items() if wanted in held), None)
            if owner is None:
                if wanted in on_demand_tools():
                    # One this session is opened without (it is told of the group, and which of
                    # its tools are not for it): answered as any tool that is not there is.
                    from config.prompts.prompts_nekopower import TOOL_UNAVAILABLE

                    raise ToolError(TOOL_UNAVAILABLE.replace("<<NAME>>", wanted))
                raise ToolError(
                    f"no tool {wanted!r}; call with `group` alone to read a group's tools ({', '.join(carried)})"
                )
            given = args.get("arguments")
            if given is None:
                given = {}
            if not isinstance(given, dict):
                raise ToolError("arguments must be an object")
            tool = carried[owner][wanted]
            missing = [
                name
                for name in tool.parameters.get("required", [])
                if not str(given.get(name) if given.get(name) is not None else "").strip()
            ]
            if missing:
                raise ToolError(f"{wanted} needs {', '.join(missing)}.\n{tool_text(tool)}")
            return await tool.execute(call.id, dict(given), call.signal, call.on_update)

        tools.append(define_tool(more_tools_schema(schemas["more_tools"], carried), more_tools))

    return tools


def on_demand_tools() -> dict[str, str]:
    """Return every tool that is reached through ``more_tools``, with the group it is in."""
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS

    return {tool: name for name, group in ON_DEMAND_GROUPS.items() for tool in group["tools"]}


def more_tools_schema(schema: dict[str, Any], carried: dict[str, Any]) -> dict[str, Any]:
    """Return the definition of ``more_tools`` for a session that has the groups ``carried``: its head, and one line for each."""
    from config.prompts.prompts_nekopower_tools import ON_DEMAND_GROUPS

    lines = [schema["description"]]
    for name, held in carried.items():
        line = f"- {name}: {ON_DEMAND_GROUPS[name]['line']}"
        without = [tool for tool in ON_DEMAND_GROUPS[name]["tools"] if tool not in held]
        if without:
            # The line names every tool of the group; this session is opened without some.
            line += f" Not for this session: {', '.join(without)}."
        lines.append(line)
    return {**schema, "description": "\n".join(lines)}


def tool_text(tool: AgentTool) -> str:
    """Return one tool of a group as a model reads it: what it does, and what it takes."""
    return f"{tool.name}: {tool.description}\n  arguments: {_compact(tool.parameters)}"


def group_text(name: str, guidance: str, tools: dict[str, AgentTool]) -> str:
    """Return a group of ``more_tools`` as a model reads it when it asks for it: what is said of it, then its tools."""
    lines = [f"Group {name}. {guidance}", "Call one with `tool` and `arguments`:"]
    lines.extend(tool_text(tool) for tool in tools.values())
    return "\n".join(lines)
