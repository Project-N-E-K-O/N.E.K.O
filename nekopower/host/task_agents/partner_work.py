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

"""Handing a part of a commission to a partner: an agent of another kind the user registered for a session.

Design document ``06``; who the partners of a session are is
``nekopower/host/partners.py``. One that is asked in is a task agent the
session started like any other (``delegation.py``), in the runtime of the
partner: its result comes back as a message, the user is asked what it
wants to do, and it starts nobody itself. One that is to change files does
so in a git worktree of its own, as a member of a leader's team does.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from typing import Any

from nekopower.host import partners as registered
from nekopower.host.ledger import Commission, Session
from nekopower.host.partners import Partner
from nekopower.host.permissions import CHOICES, CHOICES_ALWAYS_ASK, DENIED_BY_SETTINGS, OPEN_SESSION, PermissionDecision
from nekopower.host.templates import TemplateError
from .types import logger, _MAY_HAVE_PARTNERS, _PARTNER_READS, _PARTNER_WORKS, _STILL_WORKING


class PartnerWorkMixin:
    """What a session is told of its partners, and the start of one."""

    @staticmethod
    def may_have_partners(kept: Session) -> bool:
        """Whether partners may be registered for a session: it was started by nobody but the user, or for them."""
        return kept.kind in _MAY_HAVE_PARTNERS

    async def runtime_meant(self, kept: Session) -> str:
        """Return the runtime a session is in, or was made for by whoever made it or by its preset; "" where that is not settled."""
        if kept.runtime or kept.wanted_runtime:
            return str(kept.runtime or kept.wanted_runtime)
        try:
            return (await self._template_of(kept)).runtime or ""
        except RuntimeError:
            # Its preset cannot be used now, and it is not started before it can.
            return ""

    async def _partners_for(
        self, commission: Commission, kept: Session, template: Any, *, opened: bool
    ) -> tuple[Partner, ...]:
        """Return the partners a commission that starts may ask in, those that can be had now.

        One that was opened in its session before keeps to those it was told of then.
        """
        if commission.parent_id is not None or not self.may_have_partners(kept):
            return ()
        if not template.delegates or template.calls_nothing:
            return ()
        wanted = registered.read(kept.partners)
        if opened:
            # Whatever was registered or taken away since holds from the next commission on.
            told = await self._ledger.partners_told(commission.id, kept.id)
            now = {partner.runtime: partner for partner in wanted}
            wanted = tuple(now.get(runtime) or Partner(runtime) for runtime in told)
        return tuple([
            partner for partner in wanted
            if await self.partner_refusal(partner.runtime, kept.project) is None
        ])

    async def partner_refusal(self, runtime: str, project: str | None) -> str | None:
        """Return why nobody can be asked in there now (``runtime_refusal``), None where they can.

        A preset of the user's that cannot be read says nothing of the
        runtime: it is told as a part is handed over by it, and keeps
        neither a commission nor a part of the other kind from being worked on.
        """
        for preset in (_PARTNER_WORKS, _PARTNER_READS):
            try:
                return await self.runtime_refusal(runtime, preset=preset, project=project, partner=True)
            except TemplateError as exc:
                logger.info("a partner is looked at without the preset %s, which cannot be used: %s", preset, exc)
        return None

    def _partners_in(self, partners: Collection[Partner], runtime_name: str) -> tuple[Partner, ...]:
        """Of the partners of a commission, those it can ask in as it runs in this runtime."""
        if self._runtimes.capabilities(runtime_name).gateway and self._gateway is None:
            return ()
        # One of its own kind it starts with a tool it has anyway, where it has the host's tools for that.
        return tuple(item for item in partners if item.runtime != runtime_name or self._by_tool(runtime_name))

    def _by_tool(self, runtime_name: str) -> bool:
        """Whether a session of this runtime asks partners in with tools of the host's, being handed no gateway."""
        return not self._runtimes.capabilities(runtime_name).gateway

    def _partner_called(self, runtime: str) -> str:
        """Return what a partner of a runtime is called to a model."""
        from config.prompts.prompts_nekopower_partners import PARTNER_BUILTIN

        driver = self._runtimes.driver_for(runtime)
        if driver is None:
            return PARTNER_BUILTIN
        display = getattr(driver, "display", None)
        return display if isinstance(display, str) and display else runtime

    def _partners_said(self, partners: Collection[Partner], runtime_name: str) -> str:
        """Return what the message that opens a commission says of its partners, by how they are asked in there; empty for none."""
        from config.nekopower_settings import PARTNER_NOTE_MAX_TOKENS
        from config.prompts import prompts_nekopower_partners as texts
        from utils.tokenize import truncate_to_tokens

        here = self._partners_in(partners, runtime_name)
        if not here:
            return ""
        lines = [
            texts.PARTNER_LINE.format(
                name=partner.runtime,
                display=self._partner_called(partner.runtime),
                fact=(
                    texts.PARTNER_ON_OWN_ACCOUNT if self._on_own_account(partner.runtime) else texts.PARTNER_ON_HOST_MODEL
                ),
                note=(
                    texts.PARTNER_NOTE.format(note=truncate_to_tokens(partner.note, PARTNER_NOTE_MAX_TOKENS))
                    if partner.note else ""
                ),
            )
            for partner in here
        ]
        wording = texts.PARTNERS_BY_TOOL if self._by_tool(runtime_name) else texts.PARTNERS_BY_CALL
        return wording.replace("<<PARTNERS>>", "\n".join(lines))

    async def _cb_partner_start(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.hand_to_partner(self._at_work_in(session_id), payload)

    async def hand_to_partner(self, commission_id: str, payload: dict[str, Any], *, ahead: bool = False) -> dict[str, Any]:
        """Start a partner on a part of a commission; returns its ``name`` and the ``message`` the one that asked reads.

        ``payload`` is ``{"partner", "description", "prompt",
        "changes_files", "tool_call_id"}`` as the model wrote it. The user
        is asked before a kind of agent is asked in, unless what they
        answered before covers it (``_partner_let_in``). ``ahead`` of the
        call (dsh gives a call little time) that is asked and nobody is
        started. Raises ``RuntimeError`` with what the model is told where
        the part is not handed over.
        """
        from config import nekopower_settings as settings
        from config.prompts import prompts_nekopower_brain as brain
        from config.prompts import prompts_nekopower_partners as texts

        parent = await self._ledger.get(commission_id)
        if parent is None:
            raise RuntimeError("unknown commission")
        if parent.parent_id is not None:
            raise RuntimeError("a child task agent cannot start further task agents")
        place = await self._ledger.get_session(parent.session_id) if parent.session_id else None
        self._may_hand_over_now(commission_id, parent)
        assert place is not None
        over = await self._template_of(place)
        partner = self._partner_named(commission_id, over, payload.get("partner"))
        description = " ".join(str(payload.get("description") or "").split())
        prompt = str(payload.get("prompt") or "")
        if not description or not prompt.strip():
            raise RuntimeError(texts.PARTNER_INCOMPLETE)
        display = self._partner_called(partner.runtime)
        changes = payload.get("changes_files") is True
        preset = _PARTNER_WORKS if changes else _PARTNER_READS
        try:
            template = await asyncio.to_thread(self.templates.resolve, preset, place.project)
        except TemplateError as exc:
            raise RuntimeError(f"the preset {preset!r} cannot be used: {exc}") from exc
        if changes:
            if not template.under(over).changes_files:
                raise RuntimeError(texts.PARTNER_ONLY_READS)
        elif not self._keeps_to_reading(partner.runtime):
            raise RuntimeError(texts.PARTNER_NOT_HELD.format(display=display))
        await self._runtime_wanted(parent, place, partner.runtime, preset, partner=True)
        if place.kind == "project":
            working = len(await self._ledger.select(parent_id=parent.id, statuses=_STILL_WORKING))
            if working >= settings.TEAM_MAX_WORKING:
                raise RuntimeError(brain.START_TEAM_TOO_MANY.format(most=settings.TEAM_MAX_WORKING, working=working))
        home = await self._child_workdir(parent, None)
        if changes:
            await self._room_for_a_tree(parent, home)
        # (One that works with the host's own tools is no other program let into the project.)
        if self._runtimes.capabilities(partner.runtime).native_tools:
            await self._partner_let_in(parent, place, partner, ahead=ahead, title=description, preset=preset)
        if ahead:
            return {}
        called = payload.get("tool_call_id") or self._call_behind(commission_id, payload)
        name, child = await self._start_child(
            parent, name=None, description=description, prompt=prompt, preset=preset, workdir=home,
            chosen={"partner": True, **({"seat": "tree"} if changes else {})}, runtime=partner.runtime,
            tool_call_id=called if isinstance(called, str) else None,
        )
        if changes:
            without = await self._got_no_tree([child.id], settings.TEAM_START_WAIT_SECONDS)
            if child.id in without:
                raise RuntimeError(texts.PARTNER_NO_TREE.format(reason=without[child.id]))
        return {"name": name, "message": texts.PARTNER_STARTED.format(name=name, display=display)}

    async def _partner_let_in(
        self, parent: Commission, place: Session, partner: Partner, *, ahead: bool, title: str, preset: str
    ) -> None:
        """Ask the user before a kind of agent is asked in, as the settings have it for ``OPEN_SESSION``; raises where it may not be.

        What they answer covers what it says: this once, this session, or
        always, which is for that kind in this project alone and changes
        no setting. Of parts handed out at once, one asks and the others go
        by the answer where that covers them. Declined, it is not asked
        again for this commission.
        """
        from config.prompts import prompts_nekopower_partners as texts

        display, runtime = self._partner_called(partner.runtime), partner.runtime
        live = self._sessions[parent.id]
        detail = {
            "tool": texts.PARTNER_TOOL, "title": title, "by": place.name, "runtime": runtime, "partner": display, "preset": preset,
        }
        async with live.partner_ask:
            mode, reason = await self._permissions.mode(OPEN_SESSION), None
            allowed, why = await self._ledger.partner_ruling(parent, runtime) or (None, "")
            if mode == "deny":
                reason = DENIED_BY_SETTINGS
            elif mode != "allow" and allowed is False:
                reason = why
            elif mode == "always_ask" or mode == "first_ask" and not allowed:
                decision = await self._asked_about_partner(parent.id, detail, mode, ahead=ahead)
                if not decision.allow:
                    reason = decision.reason or "declined"
                    if reason != DENIED_BY_SETTINGS:
                        await self._ledger.append_event(parent.id, "partner_declined", {"runtime": runtime, "reason": reason})
                elif decision.choice in ("always", "session"):
                    covers = "project" if decision.choice == "always" else "commission"
                    await self._ledger.append_event(parent.id, "partner_allowed", {"runtime": runtime, "covers": covers})
        if reason is not None:
            raise RuntimeError(texts.PARTNER_NOT_ALLOWED.format(display=display, reason=reason))
        # The user may have taken a while: looked at once more.
        self._may_hand_over_now(parent.id, await self._ledger.get(parent.id))

    async def _asked_about_partner(
        self, commission_id: str, detail: dict[str, Any], mode: str, *, ahead: bool
    ) -> PermissionDecision:
        """Put it to the user; asked ``ahead`` of the call, the answer is kept for that call, as ``_may_open`` keeps one."""
        from config.nekopower_settings import GATEWAY_CLEARED_CALL_SECONDS

        clock = asyncio.get_running_loop().time
        ruled = self._open_rulings.pop(commission_id, None)
        if not ahead and ruled is not None and ruled[0] == detail and clock() < ruled[2]:
            return ruled[1]
        decision = await self._permissions.ask_each_time(
            commission_id, OPEN_SESSION, detail=detail, options=CHOICES_ALWAYS_ASK if mode == "always_ask" else CHOICES,
        )
        if decision.allow and await self._permissions.forbidden(OPEN_SESSION):
            # Forbidden while the question was open.
            decision = PermissionDecision(False, DENIED_BY_SETTINGS)
        if ahead and commission_id in self._sessions:
            self._open_rulings[commission_id] = (detail, decision, clock() + GATEWAY_CLEARED_CALL_SECONDS)
        return decision

    def _call_behind(self, commission_id: str, payload: dict[str, Any]) -> str | None:
        """Return the call of a session that came through the gateway without saying which it is, where its runtime can tell."""
        from config.prompts.prompts_nekopower_partners import PARTNER_TOOL

        live = self._sessions.get(commission_id)
        runtime = self._runtime_of(live) if live is not None else None
        find = getattr(runtime, "call_in_flight", None)
        if live is None or find is None:
            return None
        given = {name: value for name, value in payload.items() if name != "tool_call_id"}
        return find(live.session_id, "capability_call", {"name": PARTNER_TOOL, "arguments": given})

    def _may_hand_over_now(self, commission_id: str, parent: Commission | None) -> None:
        """Raise unless the commission is at work, or waits for the user in the middle of it, and still its session's."""
        from config.prompts.prompts_nekopower_brain import HANDED_OVER_ALREADY
        from config.prompts.prompts_nekopower_partners import PARTNER_NOT_AT_WORK

        live = self._sessions.get(commission_id)
        if live is None or live.closing or parent is None or not parent.session_id:
            raise RuntimeError(PARTNER_NOT_AT_WORK)
        if parent.status not in ("working", "waiting_user"):
            raise RuntimeError(PARTNER_NOT_AT_WORK)
        if live.handing_over is not None:
            raise RuntimeError(HANDED_OVER_ALREADY)

    def _partner_named(self, commission_id: str, template: Any, named: Any) -> Partner:
        """Return the partner of a commission a model names; raises for one it was not told of, and for a role that starts nobody."""
        from config.prompts import prompts_nekopower_partners as texts

        live = self._sessions.get(commission_id)
        there = live.partners_told if live is not None and template.delegates and not template.calls_nothing else ()
        if not there:
            raise RuntimeError(texts.PARTNER_NONE)
        wanted = str(named or "").strip()
        found = next((runtime for runtime in there if wanted and wanted in (runtime, self._partner_called(runtime))), None)
        if found is None:
            raise RuntimeError(texts.PARTNER_UNKNOWN.format(partner=wanted, names=", ".join(there)))
        return Partner(found)

    def _keeps_to_reading(self, runtime: str) -> bool:
        """Whether a session there can be held to changing no file: the host has its tools, or is asked before it writes."""
        capabilities = self._runtimes.capabilities(runtime)
        return not capabilities.native_tools or capabilities.asks_before != "none"

    async def _room_for_a_tree(self, parent: Commission, home: str | None) -> None:
        """Raise unless a worktree can be made of the directory a commission is worked on in."""
        from config import nekopower_settings as settings
        from config.prompts import prompts_nekopower_partners as texts
        from nekopower.host.tree_work import _SHOWN_STATES

        probe = await self.worktrees.probe(home) if home else None
        if probe is None or not probe.usable:
            why = (probe.detail or str(probe.reason)) if probe is not None else "it has no directory"
            raise RuntimeError(texts.PARTNER_NO_TREE.format(reason=why))
        there = len(await self._ledger.trees(project=parent.project, states=_SHOWN_STATES))
        if there >= settings.WORKTREES_PER_PROJECT:
            raise RuntimeError(texts.PARTNER_NO_ROOM.format(there=there, most=settings.WORKTREES_PER_PROJECT))

    def _asked_in_to_read(self, commission_id: str) -> bool:
        """Whether a commission is one of a partner that was asked in to read only, as it was opened."""
        live = self._sessions.get(commission_id)
        return live is not None and live.asked_in and live.changes_files is False
