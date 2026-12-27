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

"""Model tier resolution, free-quota metering, token usage accounting, and budget enforcement.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator
from typing import Any

from nekopower.host.ledger import ACTIVE_STATUSES, Commission, Session
from nekopower.host.paths import DEFAULT_PROJECT
from nekopower.host.permissions import OPEN_SESSION, USAGE_LIMIT
from nekopower.runtime_drivers import Spending, spending_of
from .lifecycle import RefCountFence
from .types import (
    logger,
    _QUOTA_RUN_REASON,
    _COPY_CHAIN_MAX,
    _LAST_REQUESTS_KEPT,
    _REFUSED_REASON,
    _USAGE_REASON,
    _WORK_REASON,
    _work_text,
    _until_tomorrow,
    _Session,
    _UsageCut,
    _keyed_lock,
)

# Late-binding read point for symbols that tests rebind on
# ``nekopower.host.task_agents`` via ``monkeypatch.setattr``. Do NOT
# from-import those names here: a from-import snapshots the value at
# import time and the facade patch would silently miss this module.
from nekopower.host import task_agents as _task_agents_facade


class BillingUsageMixin:
    """Model selection, quota metering, usage accounting, and budget methods."""

    async def change_duty(
        self, session_id: str, preset: str, *, by: str, commission_id: str | None = None, asked: bool = False
    ) -> dict[str, Any]:
        """Change the preset of a session: what its task agent may do and is told of its role, from its next start.

        ``by`` says who changes it (``ledger.PRESET_CHANGERS``), and is
        always given: left to a default, a caller that is not the user
        would pass for the user, who alone is not asked.

        For a member of a project and a session of one commission, to
        any preset but the leader's (whether a session leads a project
        or works in it is not its preset's to say). A run under way goes
        on with the tools it was opened with; the session's next start
        puts the head of its requests together anew, for the preset it
        has then, and tells it of the change (``_start``). The model it
        is sent to is settled anew, by the preset it has now
        (``_model_as``), written with the preset: from its next start too.

        To a preset that can change files from one that cannot
        (``Template.changes_files``), the user is asked first as for a
        new member that can (``OPEN_SESSION``), under ``commission_id``,
        unless it is the user who changes it: that is their word
        already; nor where the user was asked about this very change
        (``asked``: a task agent proposed it, ``_staff_duty``). A member is then given its place in the project as a
        new one that changes files would be (``seat_of_new_member``):
        beside one that works in the project's directory it works in a
        git worktree of its own. One that no longer changes files is
        taken off those the project's other members wait for. While a
        worktree of it holds work that is not landed, it is given no
        preset that cannot change files: what clashes when that work is
        landed goes back to it to be merged.

        Returns ``{"session_id", "preset", "was", "seat", "changed",
        "widened", "at_work"}``; ``at_work`` says a run of it is under
        way, which the change does not reach. Raises ``LookupError`` for
        a session that is not on record, ``PermissionError`` when the
        user did not allow it, and ``ValueError`` with a code:
        ``not_changeable`` (its kind), ``ended`` (it takes no work any
        more), ``bad_preset`` (none of that name that can be used, or
        the leader's), ``tree_not_landed``, ``no_commission`` (nothing
        to ask the user under) and ``changed_meanwhile``.
        """
        from config.prompts.prompts_nekopower_presets import PRESET_CHANGE_NOT_ALLOWED
        from nekopower.host.ledger import PRESET_CHANGED_KINDS, PRESET_OF_KIND, TREE_STATES_PENDING
        from nekopower.host.templates import SHADOW

        kept = await self._ledger.get_session(session_id)
        if kept is None:
            raise LookupError(session_id)
        if kept.kind not in PRESET_CHANGED_KINDS:
            raise ValueError("not_changeable")
        if not await self._ledger.session_alive(kept):
            raise ValueError("ended")
        if (
            not isinstance(preset, str)
            or not preset.strip()
            or preset in (PRESET_OF_KIND["project"], PRESET_OF_KIND["dialogue"], SHADOW)
        ):
            raise ValueError("bad_preset")
        at_work = self._held_by.get(kept.id) is not None
        if preset == kept.preset:
            return {
                "session_id": kept.id, "preset": kept.preset, "was": kept.preset, "seat": kept.seat,
                "changed": False, "widened": False, "at_work": at_work,
            }
        try:
            after = await self._template_of(dataclasses.replace(kept, preset=preset))
        except RuntimeError:
            raise ValueError("bad_preset") from None
        try:
            before = bool((await self._template_of(kept)).changes_files)
        except RuntimeError:
            # One whose preset cannot be used is not opened: it changes nothing as it stands.
            before = False
        widens = bool(after.changes_files) and not before
        narrows = before and not after.changes_files
        # Whatever it can do as it stands: one whose preset cannot be read just now (its
        # template was removed, or is wrong) may have a worktree all the same, from before.
        reads = not after.changes_files
        if reads and await self._ledger.trees(session_id=kept.id, states=sorted(TREE_STATES_PENDING)):
            raise ValueError("tree_not_landed")
        if widens and by != "user" and not asked:
            if not commission_id:
                raise ValueError("no_commission")
            decision = await self._permissions.check(
                commission_id,
                OPEN_SESSION,
                detail={"tool": "change_duty", "title": kept.duty or kept.name, "preset": preset},
            )
            if not decision.allow:
                raise PermissionError(PRESET_CHANGE_NOT_ALLOWED.format(reason=decision.reason or "declined"))
        seat = None
        if kept.kind == "line" and kept.seat != "own" and (widens or narrows or (reads and kept.seat == "tree")):
            # (Before it is written: it is not yet one of those the project's directory is worked in by.)
            # One that cannot change files has no worktrees made for it, whatever it could do before:
            # a start of it that is under way, and read its seat before this, makes none after it
            # (``Ledger.add_tree``).
            in_project = bool(kept.project) and kept.project != DEFAULT_PROJECT
            # (Not by itself: one whose preset cannot be read counts as one that changes files.)
            seat = await self.seat_of_new_member(str(kept.project), but=kept.id) if widens and in_project else ""
        # Where it is sent from its next start, by the preset it is given: chosen before that is
        # written and written with it, so that a start that reads its row meanwhile reads the
        # preset and the model of one and the same.
        model = await self._model_as(kept, preset)
        # (Its worktrees are looked for once more as it is written: one may have been made since.)
        changed, was, _on = await self._ledger.change_preset(
            kept.id, preset, by=by, was=kept.preset, seat=seat, without_trees=reads, model=model,
            # (Whether it has a model of its own decided what was chosen for it just now.)
            model_set=kept.model_set,
        )
        if changed is None:
            raise LookupError(session_id)
        if changed.seat == "tree" and at_work and kept.id not in self._tree_sessions:
            # A run of it is under way in the project's directory, whatever seat it has from
            # here on: the seat is for the commissions it starts after this. Until this one is
            # over it counts as one that writes there (``_works_in_tree``), and whoever waits
            # for it goes on waiting.
            self._direct_now.add(kept.id)
        # Whether it changes files in its project is looked at again: one that does no more is
        # waited for no longer (a run of it under way keeps what it was opened with, and is
        # looked at when it is over), and what waited for it may start.
        await self._note_writer(kept.id)
        return {
            "session_id": changed.id, "preset": changed.preset, "was": was, "seat": changed.seat,
            "changed": changed.preset != was, "widened": widens, "at_work": at_work,
        }

    async def _template_of(self, kept: Session) -> Any:
        """Return the template a session is opened by (``templates.Template``); raises when its preset cannot be used.

        A copy is opened as the session it was copied from (and without
        the tools every copy is without, ``_spec``): its preset is no
        template. One whose template cannot be used is not opened by
        another in its place: what it would then be allowed is not what
        its user set down.
        """
        from config.prompts.prompts_nekopower_presets import (
            PRESET_COPIED_TOO_OFTEN,
            PRESET_OF_STARTER_UNUSABLE,
            PRESET_UNUSABLE,
        )
        from nekopower.host.ledger import PRESET_OF_KIND
        from nekopower.host.templates import LEADER_WITHHELD, SHADOW, SOURCE_BUILTIN, TemplateError, builtin_templates

        source = kept
        for _ in range(_COPY_CHAIN_MAX):
            if source.kind != "fork" or not source.forked_from:
                break
            origin = await self._ledger.get_session(source.forked_from)
            if origin is None:
                break
            source = origin
        else:
            if source.kind == "fork" and source.forked_from:
                # Still a copy of something after as many steps as are
                # followed: the session it began with is there, and what
                # its preset withholds is not dropped for not looking further.
                raise RuntimeError(PRESET_COPIED_TOO_OFTEN.format(most=_COPY_CHAIN_MAX))
        if source.kind == "fork" or source.preset == SHADOW:
            # A copy whose origin is not on record any more: nothing to take
            # after. It has what every copy has, and no role of its own.
            return builtin_templates()["general"]
        try:
            template = await asyncio.to_thread(self.templates.resolve, source.preset, source.project)
        except TemplateError as exc:
            raise RuntimeError(PRESET_UNUSABLE.format(name=source.preset, reason=exc)) from exc
        if source.kind == "line" and source.preset == PRESET_OF_KIND["project"] and template.source == SOURCE_BUILTIN:
            # The one session a project had in a build without leaders: it
            # did the work under the leader's preset, and goes on doing it
            # as one that works. Under a template of the user's that stands
            # in the leader's place it keeps that one, and what it withholds.
            try:
                template = await asyncio.to_thread(self.templates.resolve, PRESET_OF_KIND["line"], source.project)
            except TemplateError as exc:
                raise RuntimeError(PRESET_UNUSABLE.format(name=PRESET_OF_KIND["line"], reason=exc)) from exc
        if source.kind == "project":
            # A leader does none of the work, whatever template stands in
            # the built-in one's place: what it hands out is done by those
            # it hands it to.
            missing = tuple(tool for tool in LEADER_WITHHELD if tool not in template.withheld())
            if missing:
                template = dataclasses.replace(template, withhold_own=(*template.withhold_own, *missing))
        if source.kind in ("child", "line") and source.parent_id:
            # (A member a leader handed a commission to keeps what the
            # leader is without itself only: ``Template.under``.)
            # A task agent another one started is that one's hands: it works
            # in the same directory, on the same commission, with what the
            # user allowed that commission. What the starter's preset keeps
            # from it, its task agent does not hand back. (No built-in preset
            # both withholds a tool and starts task agents; a template of the
            # user's may.) A starter that is not on record any more withholds
            # nothing that can be told.
            starter = await self._ledger.get_session(source.parent_id)
            if starter is not None:
                try:
                    over = await self._template_of(starter)
                except RuntimeError as exc:
                    # Said as what it is: the preset named is the starter's,
                    # not the one this task agent was started with.
                    raise RuntimeError(PRESET_OF_STARTER_UNUSABLE.format(reason=exc)) from exc
                template = template.under(over)
        return template

    # -- which model a session is sent to ----------------------------------

    async def model_default_of(self, preset: str, project: str | None) -> str:
        """Return a preset's default model for a project, as its template says (``Template.model``)."""
        from nekopower.host.role_models import INHERIT
        from nekopower.host.templates import TemplateError, builtin_templates

        try:
            template = await asyncio.to_thread(self.templates.resolve, preset, project)
        except TemplateError:
            # A session of it is not opened (``_template_of``); what it
            # would be sent to is said as the built-in preset of the name has it.
            found = builtin_templates().get(preset)
            return found.model if found is not None else INHERIT
        return template.model

    async def session_model(self, kept: Session, *, record: bool = True) -> Any:
        """Return the model a session's task agent is sent to now (``role_models.Choice``).

        Settled when the session is made: by the setting of its preset,
        else its default, and written on its row (with ``record``; a look
        that is only a look leaves the row alone). A session that was
        settled is sent to the slot it was settled on, which is read anew
        (an address or a key the user changed there is taken); when that
        slot cannot be used any more, to its preset's default, with why
        on its row. A copy is sent where the session it was copied from is.
        """
        return await self._session_model(kept, record=record, depth=0)

    async def _session_model(self, kept: Session, *, record: bool, depth: int) -> Any:
        from nekopower.host.role_models import LASTING_REASONS, SlotUnavailable, dataclass_replace, recorded

        if depth > _COPY_CHAIN_MAX:
            # Started by, or copied from, more sessions in a row than are
            # followed: as if there were none to follow.
            return await self.role_models.agent_default()
        if kept.kind == "fork" and kept.forked_from:
            origin = await self._ledger.get_session(kept.forked_from)
            if origin is not None:
                choice = await self._session_model(origin, record=record, depth=depth + 1)
                await self._keep_model(kept, choice, record)
                return choice
        if recorded(kept):
            try:
                choice = dataclass_replace(
                    await self.role_models.again(kept.model_slot, kept.model_ident, kept.model_tier),
                    fallback=kept.model_fallback,
                )
            except SlotUnavailable as exc:
                logger.info(
                    "the model slot session %s was settled on cannot be used (%s); its preset's default is",
                    kept.id,
                    exc.code,
                )
                choice = await self._choose_model(kept, record=record, depth=depth, use_setting=False, fallback=exc.code)
                if exc.code not in LASTING_REASONS:
                    # Perhaps only for now: sent to the default this time,
                    # and what it was settled on stays.
                    return choice
        elif record:
            return await self._settle_first(kept, depth=depth)
        else:
            choice = await self._choose_model(kept, record=record, depth=depth)
        await self._keep_model(kept, choice, record)
        return choice

    async def _settle_first(self, kept: Session, *, depth: int) -> Any:
        """Settle a session that was not settled, one settling of it at a time; see ``session_model``.

        Whoever comes second finds it settled by the first, and goes by that.
        """
        from nekopower.host.role_models import LASTING_REASONS, recorded

        lock, users = self._settle_locks.get(kept.id, (asyncio.Lock(), 0))
        self._settle_locks[kept.id] = (lock, users + 1)
        try:
            async with lock:
                fresh = await self._ledger.get_session(kept.id) or kept
                if recorded(fresh):
                    return await self._session_model(fresh, record=True, depth=depth)
                choice = await self._choose_model(fresh, record=True, depth=depth)
                if fresh.model_set and choice.fallback and choice.fallback not in LASTING_REASONS:
                    # The model the user set for it cannot be used, perhaps only for now (the
                    # settings cannot be read, say): sent to its preset's default this once, and
                    # not settled, so that the next start tries what was set again. As for one
                    # that is settled already (``_session_model``).
                    return choice
                await self._keep_model(fresh, choice, True)
                return choice
        finally:
            # Kept while anyone else holds or waits for it: one that came
            # now would otherwise make another, and settle beside them.
            held, left = self._settle_locks[kept.id]
            if left <= 1:
                del self._settle_locks[kept.id]
            else:
                self._settle_locks[kept.id] = (held, left - 1)

    async def _choose_model(
        self, kept: Session, *, record: bool, depth: int, use_setting: bool = True, fallback: str = ""
    ) -> Any:
        """Return the model a session is settled on: the one the user set it to, else its preset's (``RoleModels.choose``).

        What the user set for this one task agent (``Session.model_set``)
        comes before what is set for its preset and before the preset's
        default. Where that slot cannot be used, the preset's default
        is, with why, as for a setting of the preset that cannot be.
        """
        from nekopower.host.role_models import SlotUnavailable, dataclass_replace

        if use_setting and kept.model_set:
            try:
                return dataclass_replace(await self.role_models.slot(kept.model_set), fallback=fallback)
            except SlotUnavailable as exc:
                logger.info(
                    "the model slot set for session %s cannot be used (%s); its preset's default is", kept.id, exc.code
                )
                use_setting, fallback = False, exc.code

        async def inherited() -> Any:
            # The session that started it; else, for one that no session
            # started, the lead of its project.
            if kept.parent_id:
                lead = await self._ledger.get_session(kept.parent_id)
            elif kept.kind != "project":
                lead = await self._ledger.lead_session(kept.lanlan_name, kept.project)
            else:
                lead = None
            if lead is None:
                return None
            return await self._session_model(lead, record=record, depth=depth + 1)

        return await self.role_models.choose(
            kept.preset, kept.project, inherited, use_setting=use_setting, fallback=fallback
        )

    async def _keep_model(self, kept: Session, choice: Any, record: bool) -> None:
        """Write on a session's row what it is sent to, where that is not what it says already."""
        from nekopower.host.role_models import recorded, same_as_kept

        if not choice.ident and recorded(kept):
            # No model is configured where it goes just now: what it was
            # settled on stays, to be read again the next time.
            return
        if record and not same_as_kept(kept, choice):
            try:
                # As chosen for the preset it was read with: for one it has no longer, it is not
                # written over what was settled for the one it has (``change_duty``).
                # Nor over what the user set for it since it was read (``set_model``).
                await self._ledger.keep_model(kept.id, kept.preset, model_set=kept.model_set, **choice.columns())
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a session settled before goes on; it is written the next time
                if not recorded(kept):
                    # Not settled before: opened now, it could be opened by
                    # another model next time, its conversation and all.
                    raise
                logger.warning("writing down the model of session %s failed", kept.id)

    async def model_of_commission(self, commission_id: str) -> dict[str, Any] | None:
        """Return what the session of a commission would be opened with now (looked at, not settled); None without a model.

        A commission that has no session yet: what a new one of hers would
        be. One at work in an open session: the model that session was
        opened with.
        """
        live = self._sessions.get(commission_id)
        if live is not None and live.model is not None:
            return {"base_url": live.model[0], "model": live.model[1]}
        commission = await self._ledger.get(commission_id)
        kept = await self._ledger.get_session(commission.session_id) if commission is not None else None
        choice = await self.session_model(kept, record=False) if kept is not None else await self._new_session_model()
        return choice.config

    async def _model_as(self, kept: Session, preset: str) -> dict[str, Any]:
        """Return which model a session is sent to as another preset, as its row says it (``Choice.columns``).

        As for one that is just made of that preset: its setting, else
        its default, which may be to follow the session that started it
        or the lead of its project (``_choose_model``). Whoever gives it
        the preset writes this with it (``Ledger.change_preset``), in
        place of what it was settled on; a run under way goes on with
        the model it was opened with, and the next start is sent to this
        one. Empty where it stays where it was: it is sent there
        already, or none can be told just now (the settings cannot be
        read, no model is configured there), and for one the user set
        a model for (``Session.model_set``): that one keeps it,
        whatever preset it is given.
        """
        from nekopower.host.role_models import same_as_kept

        if kept.model_set:
            return {}
        try:
            choice = await self._choose_model(dataclasses.replace(kept, preset=preset), record=True, depth=0)
            if choice.ident and not same_as_kept(kept, choice):
                return dict(choice.columns())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it goes on with the model it has
            logger.warning("choosing the model of session %s as another preset failed", kept.id, exc_info=True)
        return {}

    async def set_model(self, session_id: str, slot: str | None) -> dict[str, Any]:
        """Set which model one task agent is sent to, as the user asks, or take that away (``slot`` None).

        For a task agent that lasts (a project's leader, a member, one
        of one commission), by the session it works in. ``slot`` is a
        slot of the model panel that declares tool calling; without
        one it goes by its preset again, as one that is just made of
        that preset would. From its next start: a run under way goes
        on with the model it was opened with (``at_work`` in the
        answer). While one is set, a change of its preset leaves the
        model alone (``_model_as``).

        Returns ``{"session_id", "model_set", "was", "model", "changed",
        "at_work"}``. Raises ``LookupError`` for a session that is not
        on record and ``ValueError`` with a code: ``not_settable`` (its
        kind), ``ended`` (it takes no work any more), ``no_slots``,
        ``bad_value``, why the slot will not do (``slot_not_found``,
        ``model_config_unreadable``, ``capability_missing``, ...), and
        ``changed_meanwhile``.
        """
        from nekopower.host.ledger import AGENT_KINDS
        from nekopower.host.role_models import REQUIRED_CAPABILITIES, SlotUnavailable

        kept = await self._ledger.get_session(session_id)
        if kept is None:
            raise LookupError(session_id)
        if kept.kind not in AGENT_KINDS:
            raise ValueError("not_settable")
        if not await self._ledger.session_alive(kept):
            raise ValueError("ended")
        wanted = ""
        if slot is not None:
            if not isinstance(slot, str) or not slot.strip():
                raise ValueError("bad_value")
            wanted = slot.strip()
        at_work = self._held_by.get(kept.id) is not None
        columns: dict[str, Any] = {}
        if wanted:
            roles = self.role_models
            if roles.slots is None:
                raise ValueError("no_slots")
            try:
                listed = await roles.slots.list()
                found = next((item for item in listed if item.slot_id == wanted), None)
                if found is None:
                    raise ValueError("slot_not_found")
                if not set(REQUIRED_CAPABILITIES) <= set(found.capabilities):
                    raise ValueError("capability_missing")
                # As it resolves now: one that cannot be used is not set.
                columns = dict((await roles.slot(wanted)).columns())
            except SlotUnavailable as exc:
                raise ValueError(exc.code) from None
        elif kept.model_set:
            # Back to its preset: as one that is just made of it (its setting, else its default).
            try:
                choice = await self._choose_model(dataclasses.replace(kept, model_set=""), record=True, depth=0)
                if choice.ident:
                    columns = dict(choice.columns())
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - settled when it is next opened, as one that was never settled
                logger.warning("choosing the model of session %s by its preset failed", kept.id, exc_info=True)
            if not columns:
                # None could be chosen now: what is on record is the model the user set, which a
                # start would go on with as long as its slot does. Nothing is kept of it, so that
                # the next start chooses by its preset (``_session_model``).
                columns = {
                    "model_slot": "", "model_name": "", "model_ident": "", "model_fallback": "", "model_tier": "",
                    "model_free": 0,
                }
        # (Written only where its preset is still the one a model was chosen by: ``changed_meanwhile``.)
        changed, was = await self._ledger.set_model(
            kept.id, wanted, was=kept.model_set, preset=kept.preset, **columns
        )
        if changed is None:
            raise LookupError(session_id)
        return {
            "session_id": changed.id, "model_set": changed.model_set or None, "was": was or None,
            "model": changed.model_name or None, "changed": changed.model_set != was, "at_work": at_work,
        }

    async def settle_model(self, session: Session) -> None:
        """Settle the model of a session that was just made (``session_model``), unless it is settled.

        One that cannot be settled now is settled when it is first opened.
        """
        from nekopower.host.role_models import recorded

        if recorded(session):
            return
        try:
            await self.session_model(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - settled when it is opened instead
            logger.warning("settling the model of session %s failed; it is settled when it is opened", session.id)

    async def _goes_free(self, kept: Session | None) -> bool:
        """Return whether what a session would send now goes with the built-in free key.

        By where it is sent as things are now (``session_model``, looked
        at): its slot may have been given a key of the user's own since it
        last ran. None (a new one), by what it would be settled on. Not
        known: as if it did, so it is counted as before there were settings.
        """
        # Where it goes on: where it was opened last (what was said there stays there),
        # or, opened nowhere yet, where it was asked to run.
        goes_to = (kept.runtime or kept.wanted_runtime) if kept is not None else ""
        if goes_to and self._on_own_account(goes_to, kept.account):
            # A runtime that works on the user's own account there.
            return False
        try:
            choice = await (self.session_model(kept, record=False) if kept is not None else self._new_session_model())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - counted, as it was before
            logger.warning("whether a session goes with the free key could not be told; it is counted")
            return True
        return bool(choice.free)

    def _spending(self, runtime_name: str, account: str) -> Spending:
        """Return who pays for what a session does, and what is told of its usage, by the runtime and the account it has (``spending_of``)."""
        return spending_of(runtime_name, account, self._runtimes.capabilities(runtime_name))

    def _on_own_account(self, runtime_name: str, account: str = "") -> bool:
        """Whether a session of a runtime that is there to work in works on the user's own account with its maker."""
        return self._runtimes.driver_for(runtime_name) is not None and self._spending(runtime_name, account).route == "own"

    async def _account_of(self, commission: Commission) -> str:
        """Return the account the session of a commission works with; "" where it has none, or cannot be read."""
        live = self._sessions.get(commission.id)
        if live is not None:
            return live.account
        kept = await self._ledger.get_session(commission.session_id) if commission.session_id else None
        return kept.account if kept is not None else ""

    async def _charge(self, free: bool, key: str) -> bool:
        """Count a model request against the free daily quota, for a session whose requests go with the free key.

        Returns whether it may be made. One that goes with another key
        is not counted and always may.
        """
        meter = getattr(self, "_meter", None)
        if not free or meter is None:
            return True
        allowed = bool(await meter(key))
        self._note_quota(allowed)
        return allowed

    async def _record_free_tokens(self, free: bool, key: str, event: dict[str, Any]) -> bool:
        """Record billable (non-cached input, output) tokens of one free-tier model response.

        Returns False once today's free quota has been reached; returns True
        otherwise (including for non-free sessions, absent token meters, or
        meter failures so accounting errors never interrupt active work).
        """
        token_meter = getattr(self, "_token_meter", None)
        if not free or token_meter is None:
            return True

        def _nonneg(name: str) -> int:
            value = event.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return max(0, int(value))
            return 0

        # Non-cached input = fresh input + cache write; cache_read hits are unlimited.
        input_tokens = _nonneg("input") + _nonneg("cache_write")
        output_tokens = _nonneg("output")
        if input_tokens == 0 and output_tokens == 0:
            return True
        try:
            still_ok = await token_meter(key, input_tokens, output_tokens)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a meter that cannot record does not stop the work
            logger.warning("recording a task agent's model token usage failed", exc_info=True)
            return True
        return bool(still_ok)

    async def _pay_first_request(self, session: _Session) -> bool:
        """Count a session's first model request before it is made; False when the quota is used up.

        A meter that cannot count does not stop the work. One that was
        counted before the commission was woken (``_count_ahead``) is not
        counted again.
        """
        meter = getattr(self, "_meter", None)
        if meter is None:
            return True
        if session.commission_id in self._prepaid_starts:
            self._prepaid_starts.discard(session.commission_id)
            session.prepaid_requests += 1
            return True
        if not session.free:
            # Not sent with the free key: nothing is counted.
            return True
        try:
            allowed = await meter(session.commission_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a meter that cannot count does not stop the work
            logger.warning("counting a task agent's model request failed", exc_info=True)
            return True
        self._note_quota(bool(allowed))
        if allowed:
            session.prepaid_requests += 1
        return bool(allowed)

    def _note_quota(self, allowed: bool, *, asked_again: bool = False, now: float | None = None) -> None:
        """Remember whether the quota had a request left; what waited for it is tried again when it has.

        ``asked_again``: it was asked though it was known to be used up
        (the time to ask again had come), so a refusal sets that time anew.
        ``now``: optional clock reading captured before an async quota check so a
        pre-midnight check that returns after midnight does not lock out the new day;
        when provided, every denial monotonically advances ``_quota_asked_again_at``
        so a new-day refusal refreshes an expired lockout while untimestamped
        ``asked_again=False`` calls keep their existing backoff window intact.
        """
        quota_out = bool(getattr(self, "_quota_out", False))
        if allowed:
            self._quota_asked_again_at = 0.0
            if quota_out:
                self._quota_out = False
                kick = getattr(self, "_kick_waker", None)
                if callable(kick):
                    kick()
        elif not allowed:
            self._quota_deny_epoch = int(getattr(self, "_quota_deny_epoch", 0)) + 1
            if asked_again or not quota_out or now is not None:
                self._quota_out = True
                # The quota is for a day: asked again after the next midnight,
                # and not on every occasion until then. Never let a stale
                # pre-midnight denial shorten a newer day's active lockout.
                stamp = self._ledger._clock() if now is None else now
                self._quota_asked_again_at = max(
                    float(getattr(self, "_quota_asked_again_at", 0.0)),
                    stamp + _until_tomorrow(stamp),
                )

    async def _check_shared_free_quota_blocked(self, commission_id: str) -> bool:
        """Return whether today's shared free daily quota is currently exhausted.

        Captures ``checked_at`` and ``_quota_deny_epoch`` before invoking
        ``_quota_check`` so a pre-midnight check cannot lock out the new day
        and a stale ``True`` probe cannot overwrite a concurrent denial. If a
        pre-midnight refusal returns after the next-day reset window, re-probes
        at most once under the new day's clock before blocking.
        """
        for attempt in range(2):
            now = self._ledger._clock()
            quota_out = bool(getattr(self, "_quota_out", False))
            asked_again_at = float(getattr(self, "_quota_asked_again_at", 0.0))
            if quota_out and now < asked_again_at:
                return True
            quota_check = getattr(self, "_quota_check", None)
            if quota_check is None:
                return False
            checked_at = now
            deny_epoch = int(getattr(self, "_quota_deny_epoch", 0))
            try:
                still_ok = bool(await quota_check(commission_id))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a quota refresh failure must not interrupt active work
                logger.warning("checking shared free quota before next turn failed", exc_info=True)
                still_ok = True
            if still_ok and int(getattr(self, "_quota_deny_epoch", 0)) != deny_epoch:
                after = self._ledger._clock()
                asked_again_at = float(getattr(self, "_quota_asked_again_at", 0.0))
                return bool(getattr(self, "_quota_out", False)) and after < asked_again_at
            self._note_quota(still_ok, asked_again=bool(getattr(self, "_quota_out", False)), now=checked_at)
            after = self._ledger._clock()
            asked_again_at = float(getattr(self, "_quota_asked_again_at", 0.0))
            if not still_ok:
                if after >= asked_again_at and attempt == 0:
                    continue
                return True
            return bool(getattr(self, "_quota_out", False)) and after < asked_again_at
        return True  # pragma: no cover

    async def _stop_session_for_shared_free_quota(self, session: _Session, commission_id: str) -> dict[str, Any]:
        """Fail, stop children of, and close a free-primary session on shared quota exhaustion."""
        try:
            await self._fail(commission_id, _QUOTA_RUN_REASON, said="quota_run")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - still run remaining cleanup and stop the turn
            logger.warning(
                "marking quota-exhausted commission %s failed",
                commission_id,
                exc_info=True,
            )
        try:
            await self._end_what_it_started(commission_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - still close session and stop the turn
            logger.warning(
                "stopping children of quota-exhausted commission %s failed",
                commission_id,
                exc_info=True,
            )
        try:
            await self._close_session(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - still stop the turn if closing fails
            logger.warning(
                "closing quota-exhausted session %s failed",
                session.session_id,
                exc_info=True,
            )
        return {"stop": True}

    async def _note_usage(self, session_id: str, commission_id: str | None, event: dict[str, Any]) -> None:
        """Add what one model request used to its session and to the commission it was made for, if for one.

        As the runtime reports it, which is as the provider counted it:
        what was sent that no cache had, what was read from a cache and
        written to one, and what came back. A provider that does not say
        how much it read from a cache has it all counted as sent; nothing
        is estimated. A ledger that cannot be written does not stop the work.
        """
        await self._write_usage(*self._used(session_id, commission_id, event))

    def _used(
        self, session_id: str, commission_id: str | None, event: dict[str, Any]
    ) -> tuple[tuple[str, str | None], tuple[int, int, int, int, int], int | None, int]:
        """Return what one model request used as it is written down (``_write_usage``, ``_owe``)."""

        def number(key: str) -> int:
            value = event.get(key)
            return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

        # Nothing is said of the conversation's length by the request that
        # summed it up.
        context = number("context_tokens") or None
        said = 0
        if context is not None:
            self._context_said += 1
            said = self._context_said
        return (
            (session_id, commission_id),
            (1, number("input"), number("output"), number("cache_read"), number("cache_write")),
            context,
            said,
        )

    async def _write_usage(
        self,
        key: tuple[str, str | None],
        amounts: tuple[int, int, int, int, int],
        context: int | None,
        said: int,
    ) -> None:
        """Write what requests used, with what the ledger did not take before for the same session and commission.

        The account catches up once the ledger takes it. The writing is
        a task of its own, carried through whatever becomes of whoever
        waits for it: the ledger writes in a thread, which a
        cancellation does not stop, so only what sees how the writing
        ended can tell whether it is still owed. Put down as owed by
        whoever was cancelled, what was written all the same would be
        written a second time.
        """
        if self._usage_reading and not self._closed:
            # The account of a commission is being read: put down as
            # owed, where whoever reads finds it, and written once the
            # reading is over (``_usage_read``). Begun now, it would be
            # in neither place for a moment.
            self._owe(key, amounts, context, said)
            for late in self._usage_late:
                self._owe(key, amounts, context, said, into=late)
            self._usage_put_off.add(key)
            return
        owed = self._usage_owed.pop(key, None)
        if owed is not None:
            amounts = (
                amounts[0] + owed[0],
                amounts[1] + owed[1],
                amounts[2] + owed[2],
                amounts[3] + owed[3],
                amounts[4] + owed[4],
            )
            if context is None:
                # As of the latest request that said how long it was.
                context, said = owed[5], owed[6]
        # Not a task shutting down gives up on (``_spawn``): cut off while
        # the ledger writes, it could no longer say that the writing
        # failed, and what was used would be neither written nor owed.
        session_id = key[0]
        release_usage_write = RefCountFence(self._usage_writes_for).acquire(
            session_id,
            on_zero=lambda: self._prune_idle_session_state(session_id),
        )
        try:
            writing = asyncio.ensure_future(self._usage_written(key, amounts, context, said))
        except BaseException:
            release_usage_write()
            raise
        self._usage_writes.add(writing)

        def _usage_write_done(done: "asyncio.Task[Any]") -> None:
            self._usage_writes.discard(done)
            release_usage_write()

        writing.add_done_callback(_usage_write_done)
        await asyncio.shield(writing)

    async def _usage_written(
        self,
        key: tuple[str, str | None],
        amounts: tuple[int, int, int, int, int],
        context: int | None,
        said: int,
    ) -> None:
        # One at a time for a session: another write of it that is under
        # way has to be through (taken, or not) before this one looks at
        # what the ledger has of the conversation's length.
        async with _keyed_lock(self._usage_locks, self._usage_lock_refs, key[0], prune=False):
            # How long the conversation was, only when nothing said later
            # of the same session is written already: a request that is
            # written late is counted, and what it said of the length is
            # the older.
            newest = context is not None and said > self._context_written.get(key[0], 0)
            try:
                await self._ledger.add_usage(
                    session_id=key[0],
                    commission_id=key[1],
                    requests=amounts[0],
                    tokens_in=amounts[1],
                    tokens_out=amounts[2],
                    cache_read=amounts[3],
                    cache_write=amounts[4],
                    context_tokens=context if newest else None,
                )
            except Exception:  # noqa: BLE001 - what was used is for showing and for the limit; the work goes on
                logger.warning("writing down what a model request used failed; written later", exc_info=True)
                # With what came to be owed meanwhile, whichever of the
                # two said later how long the conversation was.
                self._owe(key, amounts, context, said)
            else:
                if newest:
                    self._context_written[key[0]] = max(said, self._context_written.get(key[0], 0))

    def _owe(
        self,
        key: tuple[str, str | None],
        amounts: tuple[int, int, int, int, int],
        context: int | None,
        said: int,
        *,
        into: dict[Any, Any] | None = None,
    ) -> None:
        """Put what requests used down as owed, with what is owed of the same session and commission already.

        ``into``: noted there instead, in the same way.
        """
        owed = self._usage_owed if into is None else into
        before = owed.get(key, (0, 0, 0, 0, 0, None, 0))
        # How long the conversation was, as of whichever said so later.
        length = (context, said) if context is not None and said > before[6] else (before[5], before[6])
        owed[key] = (
            amounts[0] + before[0],
            amounts[1] + before[1],
            amounts[2] + before[2],
            amounts[3] + before[3],
            amounts[4] + before[4],
            *length,
        )

    @contextlib.asynccontextmanager
    async def _usage_read(self) -> AsyncIterator[None]:
        """Keep what was used where it is while the account of a commission is read.

        What was used is in the ledger or owed, and while it is being
        written in neither: taken from what is owed, and not in the
        ledger yet. So the writes under way are waited for first (each
        ends in the ledger or owed again), and none begins until the
        reading is over: what is to be written meanwhile is put down
        as owed (``_write_usage``), and written right after. Whoever
        reads the ledger and what is owed in here reads each thing
        that was used once.
        """
        self._usage_reading += 1
        try:
            await self._usage_at_rest()
            yield
        finally:
            self._usage_read_over()

    async def _usage_at_rest(self) -> None:
        """Wait until no write of usage is under way: each has ended in the ledger, or as owed again."""
        while self._usage_writes:
            await asyncio.wait(list(self._usage_writes))

    def _usage_read_over(self) -> None:
        """Let usage be written again, now that an account is read; what was put off is written."""
        self._usage_reading -= 1
        if not self._usage_reading and self._usage_put_off:
            # What was put off is written now, and that only: what was
            # owed before this, because the ledger did not take it, is
            # tried again when it always was, and not with every
            # reading. With the writes of usage, which shutting down
            # waits for and does not cut off.
            put_off, self._usage_put_off = self._usage_put_off, set()
            if not self._closed:
                writing = asyncio.ensure_future(self._write_put_off(put_off))
                self._usage_writes.add(writing)
                writing.add_done_callback(self._usage_writes.discard)

    async def _write_put_off(self, keys: set[tuple[str, str | None]]) -> None:
        """Write what was put off while the account of a commission was read, each once."""
        for key in keys:
            if key in self._usage_owed:
                await self._write_usage(key, (0, 0, 0, 0, 0), None, 0)

    async def _settle_usage(self) -> None:
        """Write what is owed of usage before the host is gone, as far as that can be done in the time a start gets.

        What is owed is tried once more, each once. Writes under way
        are waited for and not cancelled (how each ends is for it to
        tell), and what one of them turns out to have failed with
        while this goes on is tried as well. What is still owed after
        that, or still being written, is lost with the host.
        """
        loop = asyncio.get_running_loop()
        until = loop.time() + _task_agents_facade._SHUTDOWN_START_WAIT_SECONDS
        tried: set[tuple[str, str | None]] = set()

        def being_written(session_id: str) -> bool:
            lock = self._usage_locks.get(session_id)
            return lock is not None and lock.locked()

        while loop.time() < until:
            # What is owed first, and not what a write under way holds up
            # (one write of a session at a time): that is looked at again
            # once the write is through.
            owed = [key for key in self._usage_owed if key not in tried and not being_written(key[0])]
            if owed:
                tried.update(owed)
                for key in owed:
                    if key not in self._usage_owed:
                        continue
                    try:
                        await asyncio.wait_for(
                            self._write_usage(key, (0, 0, 0, 0, 0), None, 0), max(0.01, until - loop.time())
                        )
                    except asyncio.TimeoutError:
                        break
                continue
            if not self._usage_writes:
                break
            await asyncio.wait(
                list(self._usage_writes),
                timeout=max(0.0, until - loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
        if self._usage_owed or self._usage_writes:
            logger.warning("what model requests used could not all be written before the host shut down")

    def _settle_usage_of(self, session_id: str) -> None:
        """Have what is owed of a session's usage written, now that nothing is at work in it.

        Without this it would be written only with the next request of
        the same session and commission, and the last request of a
        commission has none after it. Tried once; what the ledger does
        not take this time either stays owed, and the host tries once
        more when it shuts down.
        """
        if not self._closed and any(key[0] == session_id for key in self._usage_owed):
            self._spawn(self._write_owed_usage(session_id))

    async def _write_owed_usage(self, session_id: str | None = None) -> None:
        """Try once to write what is owed of one session's usage, or of every session's."""
        for key in [key for key in self._usage_owed if session_id is None or key[0] == session_id]:
            if key in self._usage_owed:
                await self._write_usage(key, (0, 0, 0, 0, 0), None, 0)

    async def _observe_prompt_cache_ttl(
        self,
        session_id: str,
        *,
        base_url: Any,
        model_name: Any,
        cache_read: int,
        cache_write: int,
        cache_write_1h: int | None = None,
        request_started_at: Any = None,
        prefix_changed: bool = False,
        carries_on_for: str | None = None,
    ) -> None:
        """Shared bidirectional prompt-cache TTL observer for task agent and dialogue sessions."""
        if self._model_capabilities is None or not model_name:
            return
        import math

        from nekopower.host.model_capabilities import model_key

        wall_now = self._ledger._clock()
        req_start = (
            min(wall_now, float(request_started_at))
            if isinstance(request_started_at, (int, float))
            and not isinstance(request_started_at, bool)
            and math.isfinite(request_started_at)
            and float(request_started_at) > 0
            else wall_now
        )
        cur_key = model_key(base_url, model_name)
        clean_read = max(0, int(cache_read))
        clean_write = max(0, int(cache_write))
        if prefix_changed:
            prev = None
        else:
            prev = self._last_cache_request_at.get(session_id)
            if prev is None and carries_on_for is not None:
                prev = self._last_cache_request_at.get(carries_on_for)
        gap_seconds: float | None = None
        if isinstance(prev, tuple) and len(prev) == 3 and prev[2] == cur_key:
            prev_start, prev_end, _prev_key = prev
            # Use request start time (not response end time) so slow generation
            # never inflates the learned cache TTL lower bound:
            # - Hit proves cache survived from prev_end to req_start.
            # - Miss proves cache expired within req_start - prev_start.
            anchor = prev_end if clean_read > 0 else prev_start
            gap_seconds = max(0.0, req_start - anchor)
        self._last_cache_request_at.pop(session_id, None)
        self._last_cache_request_at[session_id] = (req_start, wall_now, cur_key)
        while len(self._last_cache_request_at) > _LAST_REQUESTS_KEPT:
            oldest_sid = next(iter(self._last_cache_request_at))
            if oldest_sid == session_id:
                break
            del self._last_cache_request_at[oldest_sid]
        try:
            await self._model_capabilities.observe_cache_usage(
                base_url,
                model_name,
                gap_seconds=gap_seconds,
                cache_read=clean_read,
                cache_write=clean_write,
                cache_write_1h=cache_write_1h,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - TTL observation is best effort
            logger.debug("observing prompt-cache TTL usage failed", exc_info=True)

    @staticmethod
    def _record_token_tracker_usage(
        event: dict[str, Any],
        *,
        model: str,
        call_type: str,
    ) -> None:
        """Forward a runtime usage event into the host ``TokenTracker`` (best-effort, non-fatal)."""
        try:
            fresh = max(0, int(event.get("input") or 0))
            cache_read = max(0, int(event.get("cache_read") or 0))
            cache_write = max(0, int(event.get("cache_write") or 0))
            output = max(0, int(event.get("output") or 0))
            prompt_tokens = fresh + cache_read + cache_write
            raw_total = int(event.get("total_tokens") or 0)
            total_tokens = raw_total if raw_total > 0 else (prompt_tokens + output)
            if prompt_tokens <= 0 and output <= 0 and total_tokens <= 0:
                return
            from utils.token_tracker import TokenTracker

            TokenTracker.get_instance().record(
                model=model or "task_agent",
                prompt_tokens=prompt_tokens,
                completion_tokens=output,
                total_tokens=total_tokens,
                cached_tokens=cache_read,
                cache_write_tokens=cache_write,
                call_type=call_type,
                source="nekopower",
                success=True,
            )
        except Exception:  # noqa: BLE001 - token observability must never affect runtime execution
            logger.debug("forwarding task-agent usage to TokenTracker failed", exc_info=True)

    @staticmethod
    def _record_token_tracker_error(
        *,
        model: str,
        call_type: str,
    ) -> None:
        """Forward a failed runtime model request into the host ``TokenTracker`` (best-effort, non-fatal)."""
        try:
            from utils.token_tracker import TokenTracker

            TokenTracker.get_instance().record(
                model=model or "task_agent",
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                call_type=call_type,
                source="nekopower",
                success=False,
            )
        except Exception:  # noqa: BLE001 - token observability must never affect runtime execution
            logger.debug("forwarding task-agent model error to TokenTracker failed", exc_info=True)

    async def _on_usage(self, session: _Session, event: dict[str, Any]) -> None:
        """Count one model request; a commission whose quota is used up fails.

        What it used is added to the session and the commission. Against
        the daily quota it is counted as one request, unless it is the
        request that summed the conversation up, which is none of the
        run's own and was never counted there. The runtime reports usage
        once per request, after the request, so the request that uses the
        last unit still completes.
        """
        is_ephemeral = bool(event.get("ephemeral"))
        is_fallback = bool(event.get("fallback"))
        if event.get("summary"):
            tracker_call_type = "task_agent_compact"
        elif is_ephemeral:
            tracker_call_type = "task_agent_ephemeral"
        elif is_fallback:
            tracker_call_type = "task_agent_fallback"
        else:
            tracker_call_type = "task_agent"
        tracker_model = ""
        if is_fallback:
            tracker_model = str(getattr(session, "fallback_model", None) or "")
        if not tracker_model and session.model is not None and len(session.model) >= 2:
            tracker_model = str(session.model[1] or "")
        self._record_token_tracker_usage(
            event,
            model=tracker_model or "task_agent",
            call_type=tracker_call_type,
        )
        if not event.get("summary") and not is_ephemeral and not is_fallback:
            # A copy begins its requests as the session it was copied from
            # does: what a provider keeps of the one is the other's too.
            from config.nekopower_settings import TASK_AGENT_FORK_CONTINUE_HOT_SECONDS

            now = asyncio.get_running_loop().time()
            if len(self._last_request_at) > _LAST_REQUESTS_KEPT:
                # One made longer ago than that says as much as none.
                for kept, at in list(self._last_request_at.items()):
                    if now - at > TASK_AGENT_FORK_CONTINUE_HOT_SECONDS:
                        del self._last_request_at[kept]
            self._last_request_at[session.session_id] = now
            if session.carries_on_for is not None:
                self._last_request_at[session.carries_on_for] = now
            # Bidirectional prompt-cache TTL self-learning (Decision 1 Option A).
            if self._model_capabilities is not None and session.model is not None and session.model[1]:
                base_url, model_name = session.model
                raw_1h = event.get("cache_write_1h")
                cache_write_1h = int(raw_1h) if isinstance(raw_1h, int) and not isinstance(raw_1h, bool) else None
                await self._observe_prompt_cache_ttl(
                    session.session_id,
                    base_url=base_url,
                    model_name=model_name,
                    cache_read=int(event.get("cache_read") or 0),
                    cache_write=int(event.get("cache_write") or 0),
                    cache_write_1h=cache_write_1h,
                    request_started_at=event.get("request_started_at"),
                    prefix_changed=bool(event.get("prefix_changed")),
                    carries_on_for=session.carries_on_for,
                )
        await self._note_usage(session.session_id, session.commission_id, event)
        uses_free_key = bool(getattr(session, "fallback_free", False)) if is_fallback else bool(session.free)
        if not uses_free_key:
            return
        usage_key = session.commission_id or session.session_id
        meter = getattr(self, "_meter", None)
        ledger = getattr(self, "_ledger", None)
        clock = getattr(ledger, "_clock", None)
        if meter is None or session.closing or event.get("summary") or is_ephemeral:
            tok_checked_at: float | None = clock() if callable(clock) else None
            if not await self._record_free_tokens(True, usage_key, event):
                if tok_checked_at is not None:
                    self._note_quota(False, now=tok_checked_at)
                else:
                    self._note_quota(False)
            return
        if session.prepaid_requests > 0:
            # Counted before it was sent; still record its billable tokens.
            session.prepaid_requests -= 1
            tok_checked_at = clock() if callable(clock) else None
            if not await self._record_free_tokens(True, usage_key, event):
                if tok_checked_at is not None:
                    self._note_quota(False, now=tok_checked_at)
                else:
                    self._note_quota(False)
            return
        commission_id = session.commission_id
        meter_failed = False
        deny_epoch = int(getattr(self, "_quota_deny_epoch", 0))
        req_checked_at: float | None = clock() if callable(clock) else None
        try:
            allowed = bool(await meter(commission_id))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a meter that cannot count does not stop the work
            logger.warning("counting a task agent's model request failed", exc_info=True)
            allowed = True
            meter_failed = True
        tok_checked_at = clock() if callable(clock) else None
        tokens_ok = await self._record_free_tokens(True, usage_key, event)
        if not allowed or not tokens_ok:
            if not allowed and not tokens_ok:
                if req_checked_at is not None and tok_checked_at is not None:
                    deny_at: float | None = max(req_checked_at, tok_checked_at)
                else:
                    deny_at = tok_checked_at if tok_checked_at is not None else req_checked_at
            elif not tokens_ok:
                deny_at = tok_checked_at
            else:
                deny_at = req_checked_at
            if deny_at is not None:
                self._note_quota(False, now=deny_at)
            else:
                self._note_quota(False)
        elif not meter_failed and int(getattr(self, "_quota_deny_epoch", 0)) == deny_epoch:
            self._note_quota(True)
        if allowed or not session.free:
            return
        # After requests of its own: some of the work may be done.
        await self._fail(commission_id, _QUOTA_RUN_REASON, said="quota_run")
        await self._end_what_it_started(commission_id)
        await self._close_session(session)

    async def _stop_exhausted_wind_up(self, session: _Session) -> dict[str, Any] | None:
        """Stop a gracefully-interrupted child once its post-notice wrap-up budget is exhausted.

        Retains the ``_graceful_wind_up`` entry if the ledger transition or
        close transiently fails so the next step can retry cleanly.
        """
        commission_id = session.commission_id
        reason = "interrupted by another task agent (graceful wind-up exhausted)"
        try:
            moved = await self._ledger.transition(
                commission_id,
                "cancelled",
                reason=reason,
                only_from=ACTIVE_STATUSES,
                result_summary=reason,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep entry so next budget check retries cleanly
            logger.warning("transitioning exhausted graceful wind-up %s failed; retrying next step", commission_id, exc_info=True)
            return None
        if not moved.applied and (moved.commission is None or moved.commission.status != "cancelled"):
            self._graceful_wind_up.pop(commission_id, None)
            return None
        await self._end_what_it_started(commission_id)
        saved_wind_up = self._graceful_wind_up.get(commission_id)
        try:
            await self._close_session(session)
        except asyncio.CancelledError:
            if saved_wind_up is not None and commission_id not in self._graceful_wind_up:
                self._graceful_wind_up[commission_id] = saved_wind_up
            raise
        except Exception:  # noqa: BLE001 - retry on next step if close failed
            if saved_wind_up is not None and commission_id not in self._graceful_wind_up:
                self._graceful_wind_up[commission_id] = saved_wind_up
            logger.warning("closing exhausted graceful wind-up session %s failed", commission_id, exc_info=True)
            return {"stop": True}
        self._graceful_wind_up.pop(commission_id, None)
        return {"stop": True}

    # -- what a commission may use ----------------------------------------

    async def _owed_tokens(self, root: str, owed_at: dict[Any, Any] | None = None) -> int:
        """Return what the work a commission belongs to used that the ledger has not taken yet.

        Of the commission no task agent started (``root``) and of those
        that descend from it. Reported by a runtime, and not in what
        the ledger says was used: left out, the work would go past
        what it may use without the user being asked.
        """
        total = 0
        # (``owed_at``: what was owed at some point, in place of what is now.)
        for (_session_id, commission_id), owed in list((self._usage_owed if owed_at is None else owed_at).items()):
            if commission_id is None:
                # A request the host made by itself: no commission's.
                continue
            if commission_id != root:
                try:
                    standing = await self._ledger.usage_standing(commission_id)
                except Exception:  # noqa: BLE001 - whose work it is cannot be told: not counted
                    continue
                if standing is None or standing.root != root:
                    continue
            total += owed[1] + owed[2] + owed[3] + owed[4]
        return total

    def _usage_settled(self, commission: Commission) -> None:
        """Forget what was noted of the usage of a commission that is over: whether more was refused for it."""
        self._winding_up.pop(commission.id, None)
        self._refused_work.discard(commission.id)
        if commission.parent_id is None:
            self._refused_more.discard(commission.id)
        # (Of one started by another, only more work was asked about under its own name.)
        self._usage_asks.pop(commission.id, None)

    async def _persist_usage_refusal(self, commission_id: str, *, wind_up_left: int | None = None) -> None:
        """Put on record that the user refused more, and how many requests are left to wind up: another process goes by that alone."""

        async def later() -> None:
            left = self._winding_up.get(commission_id)
            holds = commission_id in self._refused_more if wind_up_left is None else left is not None
            # (Else that round is over, or the user allowed more since.)
            if holds:
                await self._ledger.note_usage_refusal(commission_id, wind_up_left=left)

        await self._put_down_at_last(
            commission_id, "usage refused",
            lambda: self._ledger.note_usage_refusal(commission_id, wind_up_left=wind_up_left), later=later,
        )

    async def _persist_usage_wind_up(self, commission_id: str, wind_up_left: int) -> None:
        """Put on record how many requests are left to wind up."""

        async def later() -> None:
            left = self._winding_up.get(commission_id)
            if left is not None:
                await self._ledger.set_usage_wind_up(commission_id, left)

        await self._put_down_at_last(
            commission_id, "wind up", lambda: self._ledger.set_usage_wind_up(commission_id, wind_up_left), later=later,
        )

    async def _usage_stopped_notice(self, commission: Commission, *, work: bool | None = None) -> tuple[str, str, dict[str, Any]]:
        """Return ``(llm_text, shown_en, ui_notice)`` for a commission stopped at its usage limit.

        ``work``: at the limit of how long it works or how many messages it is
        sent (``_cb_budget_work``), which says nothing of tokens. Not given, it
        is told by what the commission's runtime reports: one that counts no
        tokens is limited that way.
        """
        from config.prompts.prompts_nekopower_brain import USAGE_LIMIT_STOPPED_FALLBACK_EN, USAGE_LIMIT_STOPPED_TEXT
        from nekopower.host.reports import tokens_text
        from nekopower.host.task_brain import _texts

        if work is None:
            # Stopped by the limit of a runtime that counts no tokens: one of how long, or how many messages.
            work = not self._spending(commission.runtime, await self._account_of(commission)).counted
        if work:
            from config.prompts.prompts_nekopower_brain import WORK_LIMIT_STOPPED_FALLBACK_EN, WORK_LIMIT_STOPPED_TEXT

            shown = WORK_LIMIT_STOPPED_FALLBACK_EN
            return _texts(WORK_LIMIT_STOPPED_TEXT, commission.lang or "en"), shown, {
                "parts": [{"key": "agent.hudNotice.workLimitStopped", "params": {}, "fallback": shown}]
            }

        standing = await self._ledger.usage_standing(commission.id)
        used = tokens_text(standing.used if standing is not None else commission.tokens)
        llm_text = _texts(USAGE_LIMIT_STOPPED_TEXT, commission.lang or "en").format(used=used)
        shown = USAGE_LIMIT_STOPPED_FALLBACK_EN.format(used=used)
        ui_notice = {
            "parts": [
                {
                    "key": "agent.hudNotice.usageLimitStopped",
                    "params": {"used": used},
                    "fallback": shown,
                }
            ]
        }
        return llm_text, shown, ui_notice

    def _is_live_session(self, commission_id: str | None, session: _Session | None) -> bool:
        """Return True when ``session`` is still the active, non-closing slot for ``commission_id``."""
        return (
            commission_id is not None
            and session is not None
            and self._sessions.get(commission_id) is session
            and not session.closing
        )

    def _has_free_quota_tracking(self) -> bool:
        """Return whether shared free-quota tracking is configured or currently tripped."""
        return (
            getattr(self, "_token_meter", None) is not None
            or getattr(self, "_quota_check", None) is not None
            or bool(getattr(self, "_quota_out", False))
        )

    def _merge_fallback_policy(
        self, verdict: dict[str, Any] | None, deny_fallback: bool
    ) -> dict[str, Any] | None:
        """Attach ``deny_fallback: True`` to ``verdict`` when the free fallback slot is blocked."""
        if not deny_fallback:
            return verdict
        if verdict is None:
            return {"deny_fallback": True}
        merged = dict(verdict)
        merged["deny_fallback"] = True
        return merged

    async def _cb_budget_service(
        self,
        session_id: str,
        service_map: dict[str, Any],
        service_queue: Any,
        has_free_quota_tracking: bool,
    ) -> dict[str, Any] | None:
        """Enforce shared free quota on an active host service session (idle/pre-compaction)."""
        service_free_map = getattr(self, "_service_free", None)
        service_meta = service_free_map.get(session_id) if isinstance(service_free_map, dict) else None
        deny_fallback = False
        if service_meta is not None and has_free_quota_tracking:
            svc_free, svc_fb_free, svc_usage_key = service_meta
            if svc_free or svc_fb_free:
                await self._caught_up()
                if (
                    service_map.get(session_id) is service_queue
                    and isinstance(service_free_map, dict)
                    and service_free_map.get(session_id) == service_meta
                ):
                    if svc_free:
                        service_prepaid = getattr(self, "_service_prepaid", None)
                        prepaid_left = (
                            int(service_prepaid.get(session_id, 0))
                            if isinstance(service_prepaid, dict)
                            else 0
                        )
                        if prepaid_left > 0 and isinstance(service_prepaid, dict):
                            service_prepaid[session_id] = prepaid_left - 1
                        elif await self._check_shared_free_quota_blocked(svc_usage_key):
                            return {"stop": True}
                    elif svc_fb_free:
                        if await self._check_shared_free_quota_blocked(svc_usage_key):
                            deny_fallback = True
                    if (
                        service_map.get(session_id) is not service_queue
                        or service_free_map.get(session_id) != service_meta
                    ):
                        return {"stop": True}
                else:
                    return {"stop": True}
        return self._merge_fallback_policy(None, deny_fallback)

    async def _cb_budget_dialogue(
        self,
        session_id: str,
        dialogue_meta: dict[str, Any],
        has_free_quota_tracking: bool,
    ) -> dict[str, Any] | None:
        """Enforce shared free quota and per-turn token caps for 1:1 silent dialogue sessions."""
        if dialogue_meta.get("quota_exhausted"):
            return {"stop": True}
        if dialogue_meta.get("free") and has_free_quota_tracking:
            if await self._check_shared_free_quota_blocked(f"dialogue:{session_id}"):
                dialogue_meta["quota_exhausted"] = True
                return {"stop": True}
        turn_limit = int(dialogue_meta.get("usage_limit_tokens") or 0)
        if turn_limit > 0 and int(dialogue_meta.get("tokens_used") or 0) >= turn_limit:
            dialogue_meta["quota_exhausted"] = True
            return {"stop": True}
        return None

    async def _cb_budget_free_quota(
        self,
        commission_id: str,
        session: _Session,
        *,
        summary_check: bool,
        summary_required: bool,
        ephemeral_check: bool,
        ephemeral_ask_id: str,
    ) -> tuple[dict[str, Any] | None, bool, bool]:
        """Check shared free quota before a commission's next turn.

        Returns ``(verdict, deny_fallback, caught_up)``.
        """
        uses_free_primary = bool(session.free)
        uses_free_fallback = not uses_free_primary and bool(getattr(session, "fallback_free", False))
        if not (uses_free_primary or uses_free_fallback):
            return None, False, False
        # Flush pending usage events from the previous turn before graceful
        # wind-up or hand-back so daily quota exhaustion stops the next
        # free request (or blocks a free fallback slot on a BYOK session)
        # before it hits upstream.
        await self._caught_up()
        deny_fallback = False
        if self._is_live_session(commission_id, session):
            if uses_free_primary and session.free and (
                summary_check or ephemeral_check or session.prepaid_requests == 0
            ):
                prepaid_asks = getattr(self, "_prepaid_ephemeral_asks", None)
                already_paid_ephemeral = (
                    ephemeral_check
                    and bool(ephemeral_ask_id)
                    and isinstance(prepaid_asks, set)
                    and ephemeral_ask_id in prepaid_asks
                )
                if already_paid_ephemeral:
                    prepaid_asks.discard(ephemeral_ask_id)
                elif await self._check_shared_free_quota_blocked(commission_id):
                    if (
                        self._is_live_session(commission_id, session)
                        and session.free
                        and (summary_check or ephemeral_check or session.prepaid_requests == 0)
                    ):
                        if ephemeral_check:
                            return {"stop": True}, False, True
                        if summary_check and not summary_required and session.prepaid_requests > 0:
                            return {"deny_summary": True}, False, True
                        return await self._stop_session_for_shared_free_quota(session, commission_id), False, True
            elif uses_free_fallback and not session.free and bool(getattr(session, "fallback_free", False)):
                if await self._check_shared_free_quota_blocked(commission_id):
                    deny_fallback = True
        return None, deny_fallback, True

    async def _cb_budget_graceful_wind_up(
        self,
        commission_id: str,
        session: _Session,
        *,
        caught_up: bool,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Advance MULTI-06 graceful subagent interrupt wrap-up requests.

        Returns ``(verdict, caught_up)``.
        """
        if not caught_up:
            await self._caught_up()
            caught_up = True
        if self._is_live_session(commission_id, session) and commission_id in self._graceful_wind_up:
            remaining, notice = self._graceful_wind_up[commission_id], session.wind_up_notice
            if notice is not None and notice not in session.given:
                # The steered wind-up notice was withdrawn before being taken:
                # deliver it inline via the budget callback's native notice
                # channel so the model always sees it before wind-up budget runs.
                from config.prompts.prompts_nekopower import SUBAGENT_GRACEFUL_WIND_UP_NOTICE

                session.wind_up_notice = None
                self._graceful_wind_up[commission_id] = max(0, remaining - 1)
                return {"notice": SUBAGENT_GRACEFUL_WIND_UP_NOTICE}, caught_up
            if notice is None or notice in session.given[: session.taken]:
                if remaining > 0:
                    self._graceful_wind_up[commission_id] = remaining - 1
                else:
                    verdict = await self._stop_exhausted_wind_up(session)
                    if verdict is not None:
                        return verdict, caught_up
        return None, caught_up

    async def _hydrate_wind_up_left(self, commission_id: str, session: _Session) -> bool:
        """Restore persisted usage wind-up state onto ``session``.

        Returns ``False`` if ``session`` closed or left its slot while reading the ledger.
        """
        if session.wind_up_left is not None:
            return True
        persisted_left = self._winding_up.get(commission_id)
        if persisted_left is None and not session.wind_up_hydrated:
            current_commission = await self._ledger.get(commission_id)
            if not self._is_live_session(commission_id, session):
                return False
            session.wind_up_hydrated = True
            if session.wind_up_left is not None:
                # Another request of the session read it meanwhile, and may have been made by now: what it has left is that.
                return True
            if (
                current_commission is not None
                and current_commission.status == "working"
                and current_commission.wind_up_left is not None
            ):
                persisted_left = current_commission.wind_up_left
                self._winding_up[commission_id] = persisted_left
                if current_commission.parent_id is None and current_commission.usage_refused:
                    self._refused_more.add(commission_id)
        if persisted_left is not None:
            # More of a round in which it was told to hand over, in a
            # session opened anew (closed while waiting for an answer,
            # or woken after resting / host restart): with what it had left.
            session.wind_up_left = persisted_left
            session.wind_up_told_again = False
        return True

    async def _usage_standing_over(self, commission_id: str, limit: int) -> Any:
        """Return the commission's usage standing when at/over ``limit`` (including owed tokens), else None."""
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.status != "working":
            # It has reported how it ended, or waits for the user as it is.
            return None
        # With what was used and is not in the ledger yet (it did not
        # take it): used all the same, and counted once, here or there.
        # Read with no write of usage under way or beginning, which
        # would have it in neither place (a session that was let go
        # of has what it owes written by a task of its own).
        async with self._usage_read():
            standing = await self._ledger.usage_standing(commission_id)
            if standing is None:
                return None
            owed = await self._owed_tokens(standing.root)
        if owed:
            standing = dataclasses.replace(standing, used=standing.used + owed)
        allowed = standing.allowed if standing.allowed is not None else limit
        return standing if standing.used >= allowed else None

    async def _recheck_free_quota_after_wait(
        self,
        commission_id: str,
        session: _Session,
        deny_fallback: bool,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Re-check free quota and slot liveness after awaiting ledger/permission calls."""
        if not self._is_live_session(commission_id, session):
            return {"stop": True}, deny_fallback
        if not self._has_free_quota_tracking():
            return None, deny_fallback
        if session.free and session.prepaid_requests == 0:
            if await self._check_shared_free_quota_blocked(commission_id):
                if self._is_live_session(commission_id, session) and session.free and session.prepaid_requests == 0:
                    return await self._stop_session_for_shared_free_quota(session, commission_id), deny_fallback
        elif not session.free and bool(getattr(session, "fallback_free", False)):
            deny_fallback = await self._check_shared_free_quota_blocked(commission_id)
        return None, deny_fallback

    async def _resolve_usage_over_limit(
        self,
        commission_id: str,
        standing: Any,
        limit: int,
    ) -> tuple[bool, Any]:
        """Serialize per-root usage-limit approval prompts; return ``(may_continue, standing)``."""
        from nekopower.host.reports import tokens_text

        if standing.refused:
            self._refused_more.add(standing.root)
        if standing.root in self._refused_more:
            return False, standing
        async with self._usage_asks.setdefault(standing.root, asyncio.Lock()):
            # Looked at again: another task agent of the commission
            # may have asked meanwhile, and been answered.
            standing = await self._usage_standing_over(commission_id, limit)
            if standing is None:
                return True, None
            if standing.refused:
                self._refused_more.add(standing.root)
            if standing.root in self._refused_more:
                return False, standing
            # As much again, if the user allows it, from what had
            # been used when they said so: begun the moment the
            # answer is in (``_UsageCut``), and not when this
            # gets to go on, which is a while later (the
            # commission is put back to work first).
            # Of this question's answer, and of no other's: one
            # that was asked for the commission before it (by
            # something it called, say) is answered first.
            cut = _UsageCut(self)
            try:
                decision = await self._permissions.ask_each_time(
                    commission_id,
                    USAGE_LIMIT,
                    detail={"used": tokens_text(standing.used), "more": tokens_text(limit)},
                    at_answer=cut.begin,
                )
                if decision.allow:
                    # (Answered by a way that does not come by the
                    # session: it ends here, then.)
                    cut.begin()
                    # What was used before the answer and is not
                    # in the ledger is allowed on top: left out,
                    # that much of what was allowed would be
                    # gone the moment it is written.
                    owed = await cut.owed(standing.root)
                    await self._ledger.allow_usage(commission_id, limit + owed)
            finally:
                cut.end()
            if decision.allow:
                # What the ledger did not take before is tried
                # once more (the user may have taken a while).
                await self._write_owed_usage()
                return True, standing
            self._refused_more.add(standing.root)
            await self._persist_usage_refusal(standing.root)
            return False, standing

    async def _begin_wind_up(
        self, commission_id: str, session: _Session, used: int, deny_fallback: bool, *, forwarded: bool, unsent: bool,
    ) -> dict[str, Any] | None:
        """Tell a task agent that may use no more to hand over what it has, and give it the requests it has left for that.

        The last of ``_cb_budget``, once more was refused (``forwarded``,
        ``unsent``: as there).
        """
        from config.nekopower_settings import TASK_AGENT_USAGE_WIND_UP_REQUESTS
        from config.prompts.prompts_nekopower_brain import TASK_AGENT_USAGE_WIND_UP

        if not self._is_live_session(commission_id, session):
            return {"stop": True}
        try:
            await self._ledger.append_event(
                commission_id, "usage_refused", {"used": used, "requests_left": TASK_AGENT_USAGE_WIND_UP_REQUESTS}
            )
        except Exception:  # noqa: BLE001 - the note is for the record; the task agent is told all the same
            logger.warning("noting that more usage was refused failed", exc_info=True)
        stop_verdict, deny_fallback = await self._recheck_free_quota_after_wait(
            commission_id, session, deny_fallback
        )
        if stop_verdict is not None:
            return stop_verdict
        if not self._is_live_session(commission_id, session):
            return {"stop": True}
        if session.wind_up_left is not None:
            # Another request of the session was refused while this was awaited (a program may make several
            # at once), and some of those it has left may be made by now: it does not have all of them again.
            return self._merge_fallback_policy(await self._wind_up_step(session, unsent=unsent), deny_fallback)
        # The request this is asked before is the first of those it has left, where it is made (see ``forwarded``).
        session.wind_up_left = max(0, TASK_AGENT_USAGE_WIND_UP_REQUESTS - (0 if forwarded else 1))
        self._winding_up[commission_id] = session.wind_up_left
        await self._persist_usage_refusal(commission_id, wind_up_left=session.wind_up_left)
        if not self._is_live_session(commission_id, session):
            return {"stop": True}
        return self._merge_fallback_policy(
            {"notice": TASK_AGENT_USAGE_WIND_UP.format(requests=TASK_AGENT_USAGE_WIND_UP_REQUESTS)},
            deny_fallback,
        )

    async def _cb_budget(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Say, before a model request of a session, whether the work it belongs to may use more.

        The built-in runtime asks this before every request of a run,
        between two steps (``runtime/host.py``): nothing of the run is
        under way then, so nothing is cut off. What is looked at is what
        the commission no task agent started has used, the task agents it
        started counted in (``Ledger.usage_standing``), against what it
        may: the limit (``_usage_limit``: what the user set, else
        ``TASK_AGENT_USAGE_LIMIT_TOKENS``), or what the user allowed
        since. Looked at once everything the session said before it asked
        is handled (``_caught_up``): what its last request used is written
        down by then, and a report that ended the commission has ended it.
        Only a commission that is at work is asked about.

        With room left, the answer is at once and empty. With none, the
        user is asked, as for a permission (the commission waits for the
        user meanwhile, and holds its session): how much was used, and
        that as much again is asked for. Allowed, that much more may be
        used from there. Refused, or with nobody to ask, the task agent
        is told to hand over what it has (``notice``), and has a few
        requests left for that; when those are used and it has not
        reported, the commission is put down as stuck and the run ends
        (``stop``). Every task agent of the same commission is told the
        same, and none of them asks the user a second time.

        ``forwarded``: of a request that waits to be sent on, which cannot
        wait for the user: where they are to be asked, that is the answer
        (``ask``), and nobody was yet. Whoever asked then stops the turn and
        asks with ``ask``, and no request waits for that: one that is told
        to hand over has all of the requests it is told of. The same where it
        was told before, and this session of it was not yet (not ``told``).
        """
        work = payload.get("work") if isinstance(payload, dict) else None
        if isinstance(work, dict):
            return await self._cb_budget_work(session_id, work)
        quota_only = bool(payload.get("quota_only")) if isinstance(payload, dict) else False
        ephemeral_check = bool(payload.get("ephemeral")) if isinstance(payload, dict) else False
        ephemeral_ask_id = str(payload.get("ask_id") or "") if isinstance(payload, dict) else ""
        summary_check = bool(payload.get("summary")) if isinstance(payload, dict) else False
        summary_required = bool(payload.get("summary_required")) if isinstance(payload, dict) else False
        # Asked by whoever sends on the request of another maker's program, in the middle of its turn.
        forwarded = bool(payload.get("forwarded")) if isinstance(payload, dict) else False
        asking = forwarded and bool(payload.get("ask"))
        unsent = forwarded and not payload.get("told")
        # Nothing of the run is under way here: where what another task agent
        # changed is being merged into the directory this one writes in, it
        # waits until that is through (``tree_work.py``).
        if not quota_only and (not forwarded or asking):
            await self._pause_for_landing(session_id)
        limit = 0 if quota_only else await self._usage_limit()
        commission_id = self._held_by.get(session_id)
        session = self._sessions.get(commission_id or "")
        caught_up = False
        deny_fallback = False
        has_free_quota_tracking = self._has_free_quota_tracking()

        # 1. Host-owned service sessions (idle / pre-compaction) take precedence over _held_by.
        service_map = getattr(self, "_service", None)
        service_queue = service_map.get(session_id) if isinstance(service_map, dict) else None
        if service_queue is not None and isinstance(service_map, dict):
            return await self._cb_budget_service(session_id, service_map, service_queue, has_free_quota_tracking)

        # 2. 1:1 silent dialogue sessions driven by ChannelService.
        dialogue_budget_map = getattr(self, "_dialogue_budget", None)
        dialogue_meta = dialogue_budget_map.get(session_id) if isinstance(dialogue_budget_map, dict) else None
        if dialogue_meta is not None:
            return await self._cb_budget_dialogue(session_id, dialogue_meta, has_free_quota_tracking)

        # 3. Shared free-quota pre-check for active commission slots.
        if commission_id is not None and session is not None and not session.closing and has_free_quota_tracking:
            verdict, deny_fallback, caught_up = await self._cb_budget_free_quota(
                commission_id,
                session,
                summary_check=summary_check,
                summary_required=summary_required,
                ephemeral_check=ephemeral_check,
                ephemeral_ask_id=ephemeral_ask_id,
            )
            if verdict is not None:
                return verdict
        if quota_only:
            if commission_id is not None and not self._is_live_session(commission_id, session):
                return {"stop": True}
            return self._merge_fallback_policy(None, deny_fallback)

        # 4. Graceful subagent interrupt wrap-up (MULTI-06).
        if (
            session is not None and commission_id is not None and commission_id in self._graceful_wind_up
            and not session.closing and not asking
        ):
            verdict, caught_up = await self._cb_budget_graceful_wind_up(commission_id, session, caught_up=caught_up)
            if verdict is not None:
                return self._merge_fallback_policy(verdict, deny_fallback)

        # 5. Shadow-copy hand-back watch.
        if session is not None and session.carries_on_for is not None and not session.closing:
            if not caught_up:
                await self._caught_up()
                caught_up = True
            if self._is_live_session(commission_id, session) and session.hand_back is not None:
                verdict = await self._hand_back_step(session)
                if verdict is not None:
                    return self._merge_fallback_policy(verdict, deny_fallback)

        # 6. Per-commission token usage limit and wind-up enforcement.
        if limit <= 0 or commission_id is None or session is None or session.closing:
            return self._merge_fallback_policy(None, deny_fallback)
        if not caught_up:
            await self._caught_up()
        if not self._is_live_session(commission_id, session):
            return None
        if any(key[0] == session_id for key in self._usage_owed):
            await self._write_owed_usage(session_id)
            if not self._is_live_session(commission_id, session):
                return None
        if not await self._hydrate_wind_up_left(commission_id, session):
            return None
        if session.wind_up_left is not None:
            return self._merge_fallback_policy(await self._wind_up_step(session, unsent=unsent), deny_fallback)

        standing = await self._usage_standing_over(commission_id, limit)
        if standing is None:
            stop_verdict, deny_fallback = await self._recheck_free_quota_after_wait(
                commission_id, session, deny_fallback
            )
            if stop_verdict is not None:
                return stop_verdict
            return self._merge_fallback_policy(None, deny_fallback)

        if forwarded and not asking and not standing.refused and standing.root not in self._refused_more:
            # The program would give the request up before the user has answered: its turn is stopped first, and
            # then this is asked once more, as before any request (``AcpRuntime._limit_reached``).
            return {"ask": True}
        may_continue, standing = await self._resolve_usage_over_limit(commission_id, standing, limit)
        if may_continue:
            # Intentionally runs after ``_resolve_usage_over_limit`` releases
            # ``_usage_asks[standing.root]`` so the per-root permission prompt lock
            # is not held across shared free-quota probes or session teardown.
            stop_verdict, deny_fallback = await self._recheck_free_quota_after_wait(
                commission_id, session, deny_fallback
            )
            if stop_verdict is not None:
                return stop_verdict
            return self._merge_fallback_policy(None, deny_fallback)

        return await self._begin_wind_up(
            commission_id, session, standing.used, deny_fallback, forwarded=forwarded, unsent=unsent
        )

    async def _cb_budget_work(self, session_id: str, work: dict[str, Any]) -> dict[str, Any] | None:
        """Say whether a commission in a runtime that does not report what its requests use may go on working.

        Such a runtime measures how long the commission was at work and how
        many messages it was sent (``nekopower/acp/limits.py``), and asks
        this when either reaches the limit, as the tokens of a commission
        are asked about (``_cb_budget``). ``work`` is ``{"measure": "time"
        or "messages", "used": seconds or messages, "more": as many again}``,
        or ``{"standing": True}`` before a commission's opening is sent and
        before the first turn of a session it is gone on with: one the user
        allowed no more is stopped there. The answer to that says what the
        commission took so far (``took``, ``_work_so_far``), so that being
        opened again, or taken up in a session begun anew, gives it no fresh
        allowance; and what the user set the two limits to (``limits``),
        where they did.
        ``{"refused_turns": n, "inputs": the last text it was given}`` asks
        for nothing: it is told that the task agent ended so many turns in a
        row because something was not allowed (``_stuck_over_refusals``).

        The user is asked once, the same way. Allowed: the answer is ``{"allow": True}``,
        and the runtime allows as much again. Refused, or with nobody to
        ask: the task agent is told to hand over what it has (``notice``),
        in the one turn it is given for that; asked again after that, the
        commission is put down as stuck and its session closed (``stop``).
        """
        from config.prompts.prompts_nekopower_brain import TASK_AGENT_WORK_WIND_UP
        from nekopower.host.permissions import WORK_MESSAGE_LIMIT, WORK_TIME_LIMIT

        commission_id = self._held_by.get(session_id)
        session = self._sessions.get(commission_id or "")
        if commission_id is None or session is None or session.closing:
            return None
        await self._caught_up()
        if not self._is_live_session(commission_id, session):
            return None
        if not await self._hydrate_wind_up_left(commission_id, session):
            return None
        standing = work.get("standing") is True
        if session.wind_up_left is not None:
            # More was refused: as for each request asked about, so for an opening sent again.
            answer = await self._wind_up_step(session, work=True)
            return {**answer, **await self._work_so_far(commission_id)} if standing and answer and "notice" in answer else answer
        if standing:
            # Opened, or gone on with in a session begun anew: nothing was refused of it.
            return {"allow": True, **await self._work_so_far(commission_id)}
        turns = work.get("refused_turns")
        if isinstance(turns, int) and not isinstance(turns, bool) and turns > 0:
            return await self._stuck_over_refusals(session, turns, work.get("inputs"))
        measure = work.get("measure")
        if measure not in ("time", "messages"):
            return None
        try:
            used, more = float(work.get("used") or 0), float(work.get("more") or 0)
        except (TypeError, ValueError):
            return None
        category = WORK_TIME_LIMIT if measure == "time" else WORK_MESSAGE_LIMIT
        detail = {"used": _work_text(measure, used), "more": _work_text(measure, more)}
        # Of this commission alone, and not more tokens (``_refused_more``, for all it is part of).
        refused = commission_id in self._refused_work
        if not refused:
            async with self._usage_asks.setdefault(commission_id, asyncio.Lock()):
                refused = commission_id in self._refused_work
                if not refused:
                    decision = await self._permissions.ask_each_time(commission_id, category, detail=detail)
                    if decision.allow:
                        # Said in so many words: the runtime allows more on this answer only.
                        return {"allow": True}
                    self._refused_work.add(commission_id)
        if not self._is_live_session(commission_id, session):
            return {"stop": True}
        try:
            await self._ledger.append_event(commission_id, "usage_refused", {"measure": measure, "used": used})
        except Exception:  # noqa: BLE001 - the note is for the record; the task agent is told all the same
            logger.warning("noting that more work was refused failed", exc_info=True)
        # The turn it is given to hand over in is the last: asked again, it is stopped.
        # Of this commission alone: what the user refused is more time or messages for
        # it, not more tokens for the work it is part of (``usage_refused`` is that).
        session.wind_up_left = 0
        self._winding_up[commission_id] = 0
        await self._persist_usage_wind_up(commission_id, 0)
        if not self._is_live_session(commission_id, session):
            return {"stop": True}
        return {"notice": TASK_AGENT_WORK_WIND_UP}

    async def _work_so_far(self, commission_id: str) -> dict[str, Any]:
        """Return what a runtime that measures the work of a commission goes on from: ``took`` and ``limits``, each where there is any.

        ``took`` is the commission's latest ``work`` row: what its runtime
        said last that it took in all, in whichever session, be it on record
        or owed yet. A ledger that cannot be read raises: nothing is sent
        then (``AcpRuntime._standing``).
        """
        owed = self._rows_owed.get((commission_id, "work"))
        took = await self._ledger.last_event_of(commission_id, "work") if owed is None else owed.says
        limits = await self._work_limits()
        return {**({"took": took} if took else {}), **({"limits": limits} if limits else {})}

    async def _work_limits(self) -> dict[str, int]:
        """Return the limits of time and messages the user set, by name; what is not among them is the default."""
        if self.work_limits_of is None:
            return {}
        try:
            return await self.work_limits_of()
        except Exception:  # noqa: BLE001 - the defaults hold, as with nothing set
            logger.warning("reading the limits of time and messages the user set failed", exc_info=True)
            return {}

    async def _stuck_over_refusals(self, session: _Session, turns: int, inputs: Any) -> dict[str, Any]:
        """Put a commission down as stuck whose task agent ended ``turns`` turns in a row over something not allowed.

        It would go on asking for much the same, on the user's account. The
        user is told that it stopped and why, always: the HUD shows it at
        once, and she says so when the commission's own ``delivery`` has her
        speak of it (one that reports nothing, ``silent``, is on the HUD
        alone). What it started is stopped, and its session closed; said
        something to, it goes on.

        ``inputs``: how many of the texts sent to the session it had. Where
        one more is on its way (the user just said how to go on) it is not
        stopped: the answer is ``{"allow": True}``. Where the user answered
        what it asked, and the answer waits for the end of this run, the
        session is closed and the commission not put down: closed, it hands
        the answer on, and is taken up again with it.
        """
        from config.prompts.prompts_nekopower_brain import REFUSED_STOPPED_FALLBACK_EN, REFUSED_STOPPED_TEXT
        from nekopower.host.task_brain import _texts

        commission_id = session.commission_id
        # (What the user said before it asked them something says nothing of how to go on: it waits for their answer.)
        asks = session.awaiting_prompt

        def told_more() -> bool:
            return isinstance(inputs, int) and session.sent > inputs or self._more_to_say(session, before_the_answer=asks)

        commission = await self._ledger.get(commission_id)
        active = commission is not None and commission.status in ("working", "waiting_user")
        if active and told_more():
            return {"allow": True}
        if active:
            # Before its run is stopped: what the run says as it stops
            # must not turn it into a stopped one.
            session.wound_up = True
        if active and not self._answer_waits(commission_id, session.question_id):
            values = {"title": commission.title, "turns": turns}
            shown = REFUSED_STOPPED_FALLBACK_EN.format(**values)
            text = _texts(REFUSED_STOPPED_TEXT, commission.lang or "en").format(**values)
            ui_notice = {
                "parts": [{"key": "agent.hudNotice.refusedStopped", "params": values, "fallback": shown}]
            }
            # What it asked is taken back first, as in ``_takes_its_question_back``: an answer given while the
            # ledger is written is turned away, and not kept for a run whose commission is over by then.
            asked, session.question_id = session.question_id, ""
            waiting, session.awaiting_prompt = session.awaiting_prompt, False
            try:
                ended = await self._end(
                    commission_id,
                    "blocked",
                    reason=_REFUSED_REASON,
                    text=text,
                    shown=shown,
                    ui_notice=ui_notice,
                    result_summary=self._summary(text),
                    unless=told_more,
                    hold=True,
                    # With the change itself: of one that reports nothing, this is all the user hears.
                    unreported=self._reporter.hud_note(
                        commission.lanlan_name, about="refused_stopped", text=shown, ui_notice=ui_notice,
                    ) if commission.parent_id is None else None,
                )
            except BaseException:
                session.awaiting_prompt, session.question_id, session.wound_up = waiting, asked, False
                raise
            if not ended and told_more():
                session.awaiting_prompt, session.question_id, session.wound_up = waiting, asked, False
                return {"allow": True}
            try:
                await self._end_what_it_started(commission_id)
            except Exception:  # noqa: BLE001 - it is down as stuck, and the user is told: no fault makes it a failed one
                logger.warning("stopping what commission %s started failed", commission_id, exc_info=True)
        try:
            await self._close_session(session)
        except Exception:  # noqa: BLE001 - likewise; its run is stopped by the answer
            logger.warning("closing the session of commission %s failed", commission_id, exc_info=True)
        return {"stop": True}

    async def _wind_up_step(self, session: _Session, *, work: bool = False, unsent: bool = False) -> dict[str, Any] | None:
        """Let a task agent that is handing over what it has make one more request, or end its commission.

        It was told how many requests it has for that. When they are used
        and it has reported nothing that ended the commission, the
        commission is put down as stuck with the reason, what it started
        is stopped, and its session is closed.

        ``unsent``: it was not told yet, and is now in the place of the
        request, which is not made and not one of those.
        """
        if session.wind_up_left:
            left = session.wind_up_left
            if unsent:
                from config.prompts.prompts_nekopower_brain import TASK_AGENT_USAGE_WIND_UP

                session.wind_up_told_again = True
                return {"notice": TASK_AGENT_USAGE_WIND_UP.format(requests=left)}
            session.wind_up_left -= 1
            self._winding_up[session.commission_id] = session.wind_up_left
            await self._persist_usage_wind_up(session.commission_id, session.wind_up_left)
            if not self._is_live_session(session.commission_id, session):
                return {"stop": True}
            if not session.wind_up_told_again:
                # The first request of another run of the same round: what
                # it was told went with the run it was told in, and without
                # it the task agent would go on working on what it is to
                # hand over, on the requests it has left for that.
                from config.prompts.prompts_nekopower_brain import TASK_AGENT_USAGE_WIND_UP

                session.wind_up_told_again = True
                return {"notice": TASK_AGENT_USAGE_WIND_UP.format(requests=left)}
            return None
        commission_id = session.commission_id
        commission = await self._ledger.get(commission_id)
        if commission is not None and commission.status in ("working", "waiting_user"):
            text, shown, ui_notice = await self._usage_stopped_notice(commission, work=work)
            # Before its run is stopped: what the run says as it stops
            # must not turn it into a stopped one.
            session.wound_up = True
            await self._end(
                commission_id,
                "blocked",
                reason=_WORK_REASON if work else _USAGE_REASON,
                text=text,
                shown=shown,
                ui_notice=ui_notice,
                result_summary=self._summary(text),
            )
            await self._end_what_it_started(commission_id)
        await self._close_session(session)
        return {"stop": True}

    async def _usage_limit(self) -> int:
        """Return how many tokens the work on one commission may use before the user is asked; 0 for no limit.

        What the user set where they set something, else
        ``TASK_AGENT_USAGE_LIMIT_TOKENS``. Asked for each time it is looked
        at: a change holds from the next request on. A setting that cannot
        be read is none, and the default holds.
        """
        from config.nekopower_settings import TASK_AGENT_USAGE_LIMIT_TOKENS

        if self.usage_limit_of is not None:
            try:
                chosen = await self.usage_limit_of()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the default holds, as with nothing set
                logger.warning("reading the usage limit the user set failed", exc_info=True)
                chosen = None
            if chosen is not None and chosen > 0:
                return int(chosen)
        return int(TASK_AGENT_USAGE_LIMIT_TOKENS or 0)

    async def usage_view(self, commission: Any, standing: Any, kept: Any) -> dict[str, Any]:
        """Return ``usage_of`` from what was read of the ledger: the commission, ``Ledger.usage_standing`` of it, its session."""

        def counted(row: Any) -> dict[str, int]:
            return {
                "requests": row.requests,
                "input": row.tokens_in,
                "output": row.tokens_out,
                "cache_read": row.tokens_cache_read,
                "cache_write": row.tokens_cache_write,
                "tokens": row.tokens,
            }

        limit = await self._usage_limit()
        allowed = standing.allowed if standing is not None and standing.allowed is not None else limit
        return {
            "commission": counted(commission),
            # For a commission no task agent started, its own count as it
            # was read: one reading, so the two numbers agree.
            "used": standing.used if standing is not None and standing.root != commission.id else commission.tokens,
            "limit": allowed if limit > 0 else None,
            "session": ({**counted(kept), "context_tokens": kept.context_tokens} if kept is not None else None),
        }

    async def usage_of(self, commission_id: str) -> dict[str, Any] | None:
        """Return what a commission has used and what it may, for a display; None for an unknown one.

        ``commission`` is the commission's own count (the task agents it
        started included); ``limit`` what the work it belongs to may use
        before the user is asked, and ``used`` what that work has used
        (the same numbers, for a commission no task agent started);
        ``session`` what its session used over all its commissions, with
        the length of its conversation as of its last request. What the
        model's window is and where a conversation is summed up is told
        by ``ModelCapabilityStore.describe_window``.
        """
        commission = await self._ledger.get(commission_id)
        if commission is None:
            return None
        standing = await self._ledger.usage_standing(commission_id)
        kept = await self._ledger.get_session(commission.session_id)
        return await self.usage_view(commission, standing, kept)
