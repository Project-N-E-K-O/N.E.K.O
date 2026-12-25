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

"""First-class interactive Plan mode (``enter_plan_mode`` / ``exit_plan_mode``).

While plan mode is active, ``nekopower.runtime.permissions.make_permission_hook``
enforces a code-level write lock: every mutating tool call is rejected except
writing or editing ``<session_dir>/plan.md``. ``exit_plan_mode`` submits the
plan through the host's ``plan_approval`` callback so the user can approve,
approve and clear exploration context, edit the plan file on disk, or request
revisions. Plan state persists in the transcript under ``PLAN_NAMESPACE`` and
the plan file is re-injected across compactions so approved designs never get
lost when long explorations compact.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from config.prompts import prompts_nekopower as texts
from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.tools.base import (
    ToolCallInfo,
    ToolContext,
    ToolError,
    define_tool,
    run_cancellable,
)

PLAN_NAMESPACE = "nekopower.plan"
PLAN_FILENAME = "plan.md"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _is_trusted_plan_location(path: Path) -> bool:
    """Return True iff ``path`` is not a symlink/reparse point escaping its parent directory."""
    try:
        if os.path.islink(path):
            return False
        expected_dir = os.path.realpath(path.parent)
        expected = os.path.normcase(os.path.join(expected_dir, path.name))
        actual = os.path.normcase(os.path.realpath(path))
        return actual == expected
    except OSError:
        return False


def _read_bounded_plan(path: Path, max_tokens: int) -> tuple[str, bool, str] | None:
    """Read ``plan.md`` bounded to ``max_tokens``. Returns ``(text, truncated, full_sha256)`` or None."""
    from utils.tokenize import count_tokens, truncate_to_tokens

    if not _is_trusted_plan_location(path):
        return None
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None
    except OSError:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    digest = _sha256_text(raw)
    if count_tokens(stripped) <= max_tokens:
        return stripped, False, digest
    clipped = truncate_to_tokens(stripped, max_tokens)
    return f"{clipped.rstrip()}\n... (plan truncated at {max_tokens} tokens)", True, digest


class PlanState:
    """Per-session interactive Plan mode state persisted via ``CustomEntry``."""

    def __init__(
        self,
        plan_path: Path,
        *,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self._plan_path = Path(os.path.abspath(plan_path))
        self._on_change = on_change
        self.active: bool = False
        self.approved: bool = False
        self.approved_hash: str | None = None
        self.turns_in_plan: int = 0

    @property
    def plan_path(self) -> Path:
        return self._plan_path

    def is_plan_file(self, candidate: Path) -> bool:
        """Return True iff ``candidate`` resolves to this session's non-symlink ``plan.md``."""
        if not _is_trusted_plan_location(self._plan_path):
            return False
        try:
            expected_dir = os.path.realpath(self._plan_path.parent)
            expected = os.path.normcase(os.path.join(expected_dir, self._plan_path.name))
            target = os.path.normcase(os.path.realpath(candidate))
            return target == expected
        except OSError:
            return False

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def to_json(self) -> dict[str, Any]:
        return {
            "active": self.active,
            "approved": self.approved,
            "approved_hash": self.approved_hash,
            "turns_in_plan": self.turns_in_plan,
        }

    def restore(self, data: object) -> None:
        if not isinstance(data, dict):
            return
        self.active = bool(data.get("active", False))
        self.approved = bool(data.get("approved", False))
        raw_hash = data.get("approved_hash")
        self.approved_hash = str(raw_hash) if isinstance(raw_hash, str) and raw_hash else None
        raw_turns = data.get("turns_in_plan", 0)
        self.turns_in_plan = int(raw_turns) if isinstance(raw_turns, int) and not isinstance(raw_turns, bool) else 0

    def enter(self) -> None:
        self.active = True
        self.approved = False
        self.turns_in_plan = 0
        self._changed()

    def approve(self, digest: str | None = None) -> None:
        self.active = False
        self.approved = True
        self.approved_hash = digest
        self.turns_in_plan = 0
        self._changed()

    def clear(self) -> None:
        if not self.active and not self.approved and self.approved_hash is None:
            return
        self.active = False
        self.approved = False
        self.approved_hash = None
        self.turns_in_plan = 0
        self._changed()

    def note_turn(self) -> str | None:
        """Advance turn counter while plan mode is active and return rotated reminder when due."""
        from config.nekopower_settings import PLAN_REMINDER_INTERVAL_TURNS

        if not self.active:
            return None
        self.turns_in_plan += 1
        if self.turns_in_plan % PLAN_REMINDER_INTERVAL_TURNS != 0:
            return None
        # Rotate brief vs full reminder on successive intervals.
        cycle = self.turns_in_plan // PLAN_REMINDER_INTERVAL_TURNS
        template = texts.PLAN_MODE_REMINDER_FULL if cycle % 2 == 0 else texts.PLAN_MODE_REMINDER_BRIEF
        return template.replace("<<PLAN_PATH>>", str(self._plan_path))

    def status_summary(self) -> str | None:
        if self.active:
            return f"active (read-only lock; write plan to {self._plan_path} and call exit_plan_mode)"
        if self.approved:
            return f"approved ({self._plan_path})"
        return None


async def read_plan_for_reinject(plan: PlanState) -> str | None:
    """Read ``plan.md`` for post-compaction re-injection if plan mode is active or approved."""
    from config.nekopower_settings import PLAN_FILE_MAX_TOKENS
    from nekopower.runtime.prompt import wrap_system_reminder

    if not plan.active and not plan.approved:
        return None
    loaded = await asyncio.to_thread(_read_bounded_plan, plan.plan_path, PLAN_FILE_MAX_TOKENS)
    if loaded is None:
        return None
    body, _truncated, _digest = loaded
    header = texts.PLAN_FILE_REINJECT_HEADER.replace("<<PLAN_PATH>>", str(plan.plan_path))
    parts = [header, body]
    if plan.active:
        parts.append(texts.PLAN_MODE_REMINDER_FULL.replace("<<PLAN_PATH>>", str(plan.plan_path)))
    return wrap_system_reminder("\n\n".join(parts), tag="plan-context")


def build_plan_tools(ctx: ToolContext, schemas: dict[str, dict[str, Any]]) -> list[AgentTool]:
    """Build ``enter_plan_mode`` and ``exit_plan_mode`` when plan state and host approval are available."""
    plan = ctx.plan
    if plan is None or not ctx.top_level or "plan_approval" not in ctx.host.capabilities:
        return []

    async def enter_plan_mode(args: dict[str, Any], call: ToolCallInfo) -> str:
        del call
        if not ctx.inbox.in_direct_human_turn():
            raise ToolError(
                "enter_plan_mode can only be called during a direct human turn, not during "
                "automated, wake, or background continuation turns"
            )
        already_active = plan.active
        exists = await asyncio.to_thread(plan.plan_path.is_file)
        if not already_active:
            plan.enter()
        if ctx.file_state is not None and exists:
            # Allow incremental revision without failing read-before-edit if the model reads first.
            pass
        reason = str(args.get("reason") or "").strip()
        guidance = texts.PLAN_MODE_ENTERED_GUIDANCE.replace("<<PLAN_PATH>>", str(plan.plan_path))
        parts = [guidance]
        if already_active:
            parts.insert(0, "Plan mode is already active.")
        if reason:
            parts.append(f"Planning focus: {reason}")
        if exists:
            parts.append(texts.PLAN_MODE_EXISTING_FILE_NOTE.replace("<<PLAN_PATH>>", str(plan.plan_path)))
        return "\n\n".join(parts)

    async def exit_plan_mode(args: dict[str, Any], call: ToolCallInfo) -> str:
        from config.nekopower_settings import PLAN_FILE_MAX_TOKENS

        if not plan.active:
            raise ToolError("plan mode is not currently active; call enter_plan_mode first")
        loaded = await asyncio.to_thread(_read_bounded_plan, plan.plan_path, PLAN_FILE_MAX_TOKENS)
        if loaded is None:
            raise ToolError(
                f"plan file {plan.plan_path} does not exist or is empty; write your concrete "
                "plan to that file before calling exit_plan_mode"
            )
        plan_text, _truncated, before_digest = loaded
        summary = str(args.get("summary") or "").strip()
        payload = {
            "plan_path": str(plan.plan_path),
            "plan_text": plan_text,
            "summary": summary,
        }
        payload["tool_call_id"] = call.id
        reply = await run_cancellable(ctx.host.call(ctx.session_id, "plan_approval", payload), call)
        decision = str(reply.get("decision") or "").strip().lower()
        feedback = str(reply.get("feedback") or "").strip()
        # Re-read plan.md in case the user edited it on disk while reviewing.
        after = await asyncio.to_thread(_read_bounded_plan, plan.plan_path, PLAN_FILE_MAX_TOKENS)
        edited_by_user = after is not None and after[2] != before_digest

        if decision in ("approve", "approve_clear"):
            if after is None:
                return (
                    f"Plan was NOT approved because {plan.plan_path} was deleted, emptied, or became "
                    "unreadable during review; plan mode remains active (mutating tools remain locked). "
                    f"Restore a non-empty plan to {plan.plan_path} and call exit_plan_mode again."
                )
            final_text, _after_truncated, final_digest = after
            if decision == "approve_clear" and ctx.clear_for_plan is not None:
                cleared = await ctx.clear_for_plan(final_text)
                if not cleared:
                    raise ToolError(
                        "plan was approved, but clearing the exploration context could not be "
                        "persisted to disk; plan mode remains active so you can retry"
                    )
            plan.approve(final_digest)
            notes: list[str] = [
                "Plan approved. Write lock lifted; proceed with implementing the approved plan."
            ]
            if decision == "approve_clear":
                notes.append("Exploration history was cleared and replaced with the approved plan context.")
            if edited_by_user:
                notes.append(f"Note: the plan file was edited by the user before approval.\n\n{final_text}")
            if feedback:
                notes.append(f"User note: {feedback}")
            return "\n\n".join(notes)

        # Rejected / revision requested: keep write lock active!
        reason = feedback or "The user requested revisions before implementation."
        parts = [
            f"Plan was NOT approved; plan mode remains active (mutating tools remain locked). Feedback: {reason}"
        ]
        if edited_by_user:
            parts.append(
                f"Note: the user also edited {plan.plan_path} on disk — read it before updating."
            )
        parts.append(f"Revise {plan.plan_path} and call exit_plan_mode again when ready.")
        return "\n\n".join(parts)

    return [
        define_tool(schemas["enter_plan_mode"], enter_plan_mode),
        define_tool(schemas["exit_plan_mode"], exit_plan_mode),
    ]
