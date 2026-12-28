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

"""The host as one object: the task brain and everything it works with.

``NekoPowerHost`` builds the parts and connects them. Building it does no
work: no file is opened, no thread or process is started, nothing listens and
nothing is fetched. The ledger file is opened by the first dispatch or query,
the runtime and the gateway are started by the first task agent, and the task
agent space is first read when a task agent starts. Which runtime a task agent
runs in, and whether an optional one (``nekopower.dsh``) is installed, is
looked at when one starts, too.

Whoever embeds the host supplies what it cannot know by itself, all optional:

* ``enabled`` / ``plugins_enabled`` / ``task_agents_enabled`` - the switches;
* ``change_token`` - changes whenever the plugin list may have changed;
* ``builtins`` - lists the built-in capabilities (keyboard and mouse,
  browser) and carries their calls out; without it they are not available;
* ``on_progress`` - told about the progress of a direct plugin call, for a
  display that shows it;
* ``task_agent_meter`` - counts each model request of a task agent against the
  quota of its model, and says when none is left;
* ``on_commission`` - told whenever a commission is filed or changes its
  status (a ``Ledger.subscribe`` listener), for a display of the tasks;
* ``on_doing`` / ``on_milestone`` - told what a commission's task agent is
  doing right now, and the milestone it reported while it goes on working
  (``report`` with status ``progress``), for the card of the commission;
* ``on_builtin_activity`` - told when a commission begins and stops occupying
  the desktop or the browser (``leases.py``), for the banner that shows it;
* ``capability_enabler`` - turns on the browser, the keyboard and mouse or the
  plugins when a task agent that found one switched off asked the user to and
  was allowed (``CapabilityEnabler`` of ``gateway.py``); without it a task agent
  is not told it may ask;
* ``send_report`` - delivers an outbox row to the main server. Without it
  reports are stored and wait. Reports an earlier run left unsent go out
  from the first call that does work.

``mount.py`` does this for the agent process.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Literal

from config import nekopower_settings as settings
from nekopower.host.board import Board
from nekopower.host.capabilities import BuiltinCapabilities, CapabilityRegistry
from nekopower.host.channel import ChannelService, DialogueTurnResult
from nekopower.host.channel_adapter import (
    DefaultCharacterProvider,
    DownlinkPusher,
    ExternalChannelAdapter,
    PrefilterFn,
)
from nekopower.host.channel_consolidation import ChannelConsolidator
from nekopower.host.cron import CronScheduler
from nekopower.host.decision import ConfiguredDecisionLLM, DecisionLLM, DecisionModel, LexicalDecisionModel
from nekopower.host.disk_space import DiskGate, DiskShortage
from nekopower.host.familiar_accounts import FamiliarAccounts
from nekopower.host.outside import OutsideSessions
from nekopower.host.governance import GovernanceEngine, approval_id_from_task_id, is_approval_task_id
from nekopower.host.memory_bridge import MemoryBridge, NullMemoryBridge
from nekopower.host.shared_artifacts import SharedArtifactStore
from nekopower.host.task_agents import (
    TaskAgentManager,
    LessonSink,
    ModelConfigProvider,
    RuntimeFactory,
    UsageMeter,
    TokenUsageMeter,
    QuotaCheck,
    default_runtime_factory,
)
from nekopower.host import growth
from nekopower.host.gateway import CapabilityGateway
from nekopower.host.leases import ActivityListener, BuiltinLeases
from nekopower.host.ledger import (
    ENDED_STATUSES,
    PRESET_OF_KIND,
    PROJECT_KINDS,
    Commission,
    CronJob,
    Ledger,
    Listener,
    Session,
    new_commission_id,
)
from nekopower.host.model_capabilities import ModelCapabilityStore
from nekopower.host.orchestrator import WORKING_PRESET
from nekopower.host.outbox import OutboxSender, SendReport
from nekopower.host.page_requests import PageRequests
from nekopower.host.paths import DEFAULT_PROJECT, HostPaths
from nekopower import runtime_drivers
from nekopower.host.delivery import ManagedDelivery
from nekopower.host.permissions import PermissionGate, PermissionStore
from nekopower.host.plugin_dev import Workbench
from nekopower.host.plugin_runs import ClientFactory, PluginCatalog, PluginRunner
from nekopower.host.preferences import PreferenceStore
from nekopower.host.reports import CHANNEL_PLUGIN, CHANNEL_TASK_AGENT, Reporter
from nekopower.host.runtime_settings import AUTO, RuntimeSettingsStore
from nekopower.host.short_descriptions import ShortDescriptions
from nekopower.host.space import TaskAgentSpace
from nekopower.host.space_keeper import SpaceKeeper
from nekopower.host.storage import StorageManager
from nekopower.host.task_brain import ProgressListener, QueryAnswer, Receipt, TaskBrain, TurnCheck
from nekopower.host.tree_work import PRRepairGuard
from nekopower.host.usage_limit import UsageLimitStore
from nekopower.host.work_limit import WorkLimitStore, view as work_limit_view
from nekopower.host.wakes import SessionWakes
from nekopower.runtime.reported import after, kept_of

logger = logging.getLogger(__name__)
_PR_WORKTREE_SHUTDOWN_WAIT_SECONDS = 5.0


async def configured_task_agent_model() -> dict[str, Any] | None:
    """Return the model task agents use: the existing agent model slot.

    The address is taken as configured, ``http://`` included.
    """
    from nekopower.host.role_models import host_model_config
    from utils.config_manager import get_config_manager

    config = await asyncio.to_thread(get_config_manager(migrate=False).get_model_api_config, "agent")
    return host_model_config(config)


# The states of a session in which something is being done with it.
_SESSION_AT_WORK = ("running", "waiting", "compacting")


class HostShuttingDown(RuntimeError):
    """The host is being shut down: what was asked for is not begun."""


class ProjectUnreadable(RuntimeError):
    """The record of a project cannot be read, so it cannot be changed: it is left as it is."""


class ProjectBusy(RuntimeError):
    """Something is at work in a project, so where it works cannot be changed now. Its text is why (a code)."""


def _model_identity(base_url: Any, model: Any) -> str:
    """Return what a page tells a model by: its settings are kept by address and name, the page is given neither."""
    import hashlib

    from nekopower.host.model_capabilities import model_key

    return hashlib.sha256(model_key(base_url, model).encode("utf-8")).hexdigest()[:16]


class ProjectNotMoved(RuntimeError):
    """A project could not be put away: its directory could not be moved."""


class ModelChanged(RuntimeError):
    """The task agent model is another than the one the settings were read for. Its text is the model now."""


class NekoPowerHost:
    """The task brain with its ledger, task agents and gateway."""

    def __init__(
        self,
        *,
        root: Path | Callable[[], Path] | None = None,
        enabled: Callable[[], bool] | None = None,
        plugins_enabled: Callable[[], bool] | None = None,
        task_agents_enabled: Callable[[], bool] | None = None,
        change_token: Callable[[], Any] | None = None,
        send_report: SendReport | None = None,
        plugin_base_url: str | None = None,
        client_factory: ClientFactory | None = None,
        decision: DecisionModel | None = None,
        decision_llm: DecisionLLM | None = None,
        task_agent_model: ModelConfigProvider = configured_task_agent_model,
        runtime_factory: RuntimeFactory = default_runtime_factory,
        max_task_agents: int | None = None,
        lessons: LessonSink | None = None,
        builtins: BuiltinCapabilities | None = None,
        on_progress: ProgressListener | None = None,
        task_agent_meter: UsageMeter | None = None,
        task_agent_token_meter: TokenUsageMeter | None = None,
        task_agent_quota_check: QuotaCheck | None = None,
        on_commission: Listener | None = None,
        on_doing: Callable[[str, str], None] | None = None,
        on_milestone: Callable[[str, str], None] | None = None,
        on_builtin_activity: ActivityListener | None = None,
        dsh: Any = None,
        dsh_runtime_factory: Any = None,
        conversation: Any = None,
        model_slots: Any = None,
        capability_enabler: Any = None,
        memory_bridge: MemoryBridge | None = None,
        downlink_pusher: DownlinkPusher | None = None,
        channel_prefilter: PrefilterFn | None = None,
        default_character_provider: DefaultCharacterProvider | None = None,
    ) -> None:
        self.paths = HostPaths(root)
        # What she and the user said lately, from which a commission that
        # opens a new session is handed an excerpt. This process's own
        # (``conversation.py``), which the agent server feeds, unless
        # another is given.
        if conversation is None:
            from nekopower.host.conversation import recent_conversation

            conversation = recent_conversation()
        self.conversation = conversation
        self._enabled_switch = enabled
        self._task_agents_enabled = task_agents_enabled
        self._task_agent_model = task_agent_model
        # The runtimes there may be beside the built-in one, by name, and the one new work goes to.
        self._runtime_drivers = {
            driver.name: driver
            for driver in runtime_drivers.shipped_drivers(
                dsh, dsh_runtime_factory, dsh_root=self.paths.dsh, accounts_root=self.paths.familiar_accounts,
                programs_root=self.paths.agents,
            )
        }
        self.runtime_settings = RuntimeSettingsStore(self.paths.runtimes_json)
        # The dsh console owns its plugin commands and still addresses the
        # installation directly. Runtime creation stays behind the driver.
        self._dsh_driver: Any = self._runtime_drivers[runtime_drivers.RUNTIME_DSH]
        self.dsh = self._dsh_driver.installation
        self._dsh_driver.bind_plugin_restart(self._end_dsh_for_its_plugins)
        self.ledger = Ledger(self.paths.ledger_db, reconcile_report=self._restart_report)
        self.preferences = PreferenceStore(self.ledger)
        self.permission_store = PermissionStore(self.paths.permissions_json)
        self.permissions = PermissionGate(self.permission_store)
        self.delivery = ManagedDelivery(self.ledger, self.permissions)
        # What the user allowed "for this session" ends with the commission.
        self.ledger.subscribe(self._on_commission_change)
        if on_commission is not None:
            self.ledger.subscribe(on_commission)
        self.catalog = PluginCatalog(base_url=plugin_base_url, client_factory=client_factory, change_token=change_token)
        self.runner = PluginRunner(self.catalog, base_url=plugin_base_url, client_factory=client_factory)
        self._decision_llm = decision_llm
        if decision is None and self._decision_llm is None:
            self._decision_llm = ConfiguredDecisionLLM()
        self.short_descriptions = ShortDescriptions(self.paths.short_descriptions_json, self._decision_llm)
        # The plugin workbench, as the host reaches it: for the plugins task agents write
        # (``plugin_dev``), and for whom the gateway serves a plugin in development.
        self.workbench = Workbench(base_url=plugin_base_url, client_factory=client_factory)
        self.registry = CapabilityRegistry(
            self.catalog,
            plugins_enabled=plugins_enabled,
            builtins=builtins,
            short_descriptions=self.short_descriptions,
            development_owners=self.workbench.familiar_projects,
        )
        self.outbox = OutboxSender(self.ledger, send_report)
        self.reporter = Reporter(self.ledger, self.outbox)
        # Whether the disks have room for new work; asked by every way in from outside.
        self.disk_gate = DiskGate(
            self.paths.root,
            workdir_of=self._project_workdir,
            project_workdirs=self._project_workdirs,
            tell=self._tell_low_disk,
        )
        # Which commission is using the desktop, and which the browser.
        self.leases = BuiltinLeases(
            root_of=self._root_of,
            on_activity=on_builtin_activity,
            on_released=self.registry.builtin_released,
        )
        self.model_capabilities = ModelCapabilityStore(self.paths.model_capabilities_json)
        # What task agents keep for later commissions. The console reads and
        # edits it through this object.
        self.space = TaskAgentSpace(self.paths.space, ledger=self.ledger, outside_readable=self._outside_readable)
        self.gateway = CapabilityGateway(
            registry=self.registry,
            runner=self.runner,
            permissions=self.permissions,
            ledger=self.ledger,
            leases=self.leases,
            capability_enabler=capability_enabler,
        )
        self.task_agents = TaskAgentManager(
            ledger=self.ledger,
            preferences=self.preferences,
            permissions=self.permissions,
            runner=self.runner,
            registry=self.registry,
            reporter=self.reporter,
            paths=self.paths,
            model_config=task_agent_model,
            gateway=self.gateway,
            runtime_factory=runtime_factory,
            enabled=task_agents_enabled,
            max_concurrent=max_task_agents,
            lessons=lessons,
            meter=task_agent_meter,
            token_meter=task_agent_token_meter,
            quota_check=task_agent_quota_check,
            leases=self.leases,
            model_capabilities=self.model_capabilities,
            space=self.space,
            runtime_drivers=tuple(self._runtime_drivers.values()),
            default_runtime=self.runtime_settings.read,
            conversation=self.conversation,
            switched_on=enabled,
            # The slots of the model panel the presets' models are chosen
            # from (``role_models.PluginModelSlots``); None: every session
            # is sent to the task agent model, as before there were slots.
            model_slots=model_slots,
            workbench=self.workbench,
            on_doing=on_doing,
            on_milestone=on_milestone,
        )
        # How much the work on one commission may use before the user is
        # asked, where the user set a number of their own (``usage_limit.py``).
        self.usage_limit_store = UsageLimitStore(self.paths.usage_limit_json)
        self.task_agents.usage_limit_of = self.usage_limit_store.get
        self.work_limit_store = WorkLimitStore(self.paths.work_limit_json)
        self.task_agents.work_limits_of = self.work_limit_store.get
        # The sessions the user has in other programs (``outside.py``).
        # The names that sessions of other programs are being given just now, each with whose it is (``rename``).
        self._names_wanted: set[tuple[str, str]] = set()
        self.outside = OutsideSessions(
            self.ledger, self._runtime_drivers, state_dir=self.paths.familiar_accounts, projects=self._project_folders,
            followed=lambda: self._journal_hub.followed if self._journal_hub is not None else frozenset(),
            working=self._at_work_in, removed=lambda outside_id: self.journal_search.forget_theirs(outside_id),
        )
        self.task_agents.outside_ready = self.outside.ready
        # What pages asked for, by the numbers they gave that: for one that never heard back.
        self.requests = PageRequests(self._request_on_record)
        self.accounts = FamiliarAccounts(
            self.ledger, self._runtime_drivers, rows=self._rows_by_id, instance=self.task_agents.runtime_instance,
            let_go_of_outside=self.outside.let_go, host_model=self.task_agents.role_models.agent,
        )
        self.task_agents.default_account_of = self.accounts.default
        self.space.set_workdir_guard(
            self.task_agents.is_workdir_clearing,
            self.task_agents.wait_workdir_clear,
            any_clearing=self.task_agents.any_workdir_clearing,
            veto_clear=self.task_agents.veto_workdir_clear,
        )
        # Hands sessions what waits for them: a note another session wrote,
        # a time a task agent set for itself. Started by the first call that
        # does work, never at startup.
        self.wakes = SessionWakes(self.ledger, self.task_agents)
        self.task_agents.set_waker(self.wakes)
        # Built-in periodic and one-shot Cron scheduler. Lazy-started on first
        # use or job creation; no hardware wake timers.
        self.cron = CronScheduler(
            self.ledger,
            self._dispatch_cron_job,
            enabled=self._cron_enabled,
            on_active=self.task_agents.poke_queue,
            has_queued=self.task_agents.has_deferred_queued,
            admit=self._cron_has_room,
        )
        self.task_agents.set_cron(self.cron)
        self.task_agents.set_deferred_queue_notifier(self.cron.ensure_running)
        from nekopower.host.colony_layout import ColonyLayoutStore

        self.colony_layout = ColonyLayoutStore(self.paths.colony_layout_json)
        # A note that is on record is handed over whether or not whoever
        # wrote it is still there to say that it wrote one.
        self.ledger.subscribe_notes(self.wakes.kick)
        # Held while a task agent is made for the user (the name is looked for and taken in one go)
        # and while where a project works is changed (its sessions and its record are written as one).
        self._project_lock = asyncio.Lock()
        # Disk space inspection, retention settings, and cleanup for host-owned directories.
        self.storage = StorageManager(
            paths=self.paths,
            ledger=self.ledger,
            space=self.space,
            task_agents=self.task_agents,
            project_lock=self._project_lock,
            project_busy=self._project_busy,
            places=self.places,
        )
        # Read-only bridge to memory_server (injected from L6; defaults to safe no-op).
        self.memory_bridge: MemoryBridge = memory_bridge if memory_bridge is not None else NullMemoryBridge()
        # Composable governance engine (10 formal checks, 1A remote unlocks, unified limits & Q<id> CAS)
        # and zero-copy content-addressed shared artifact store (F<hash16>).
        self.governance = GovernanceEngine(
            self.ledger,
            self.memory_bridge,
            conversation=self.conversation,
        )
        self.shared_artifacts = SharedArtifactStore(
            self.ledger,
            self.paths,
        )
        self.channel_consolidator = ChannelConsolidator(
            ledger=self.ledger,
            memory_bridge=self.memory_bridge,
            governance=self.governance,
            enabled=enabled,
            ui_notice_fallback=self._deliver_consolidation_ui_notice,
        )
        # Reviews of finished commissions and the tidying of the space, in
        # the background; started by a commission ending, never at startup.
        self.space_keeper = SpaceKeeper(
            space=self.space,
            ledger=self.ledger,
            llm=self._decision_llm,
            session_dir_of=self.task_agents.session_dir_of,
            hold_session=self.task_agents.hold_session,
            release_session=self.task_agents.release_session,
            hold_files=self.task_agents.hold_files,
            release_files=self.task_agents.release_files,
            written_out=self.task_agents.journal_texts.written_out,
            forget_runtime_session=self._forget_in_runtimes,
            reap_work_dirs=self.storage.reap_work_dirs,
            reap_worktrees=self.storage.reap_worktrees,
            reap_governance=self.governance.cleanup_expired,
            reap_shared_artifacts=self.shared_artifacts.reap_expired,
            consolidate_channels=self.channel_consolidator.run_due_channels,
            is_tainted=self.task_agents.is_commission_tainted,
        )
        self.storage.attach_space_keeper(self.space_keeper)
        self.ledger.subscribe(self.space_keeper.watch)
        # The presets sessions are opened by, and the board of sessions a
        # page shows: both read when they are asked for.
        self.templates_store = self.task_agents.templates
        self._board = Board(
            ledger=self.ledger,
            space=self.space,
            templates=self.templates_store,
            paths=self.paths.space,
            model=self._task_agent_model_name,
        )
        # The journals of the sessions, and what is pushed of them to a page while one is open
        # (``nekopower.host.journal``): made when first asked for.
        self._journal: Any = None
        self._journal_search: Any = None
        self._journal_hub: Any = None
        self._journal_hub_lock = asyncio.Lock()
        # The whole of its long texts goes with a commission that becomes another session's: they are
        # read, and cleaned, with the session it is in.
        self.ledger.subscribe_moves(self._move_journal_texts)
        # A plugin's request for confirmation is put to the user by the
        # gateway, through the same waiting the task agents' own questions use.
        self.gateway.set_ask_user(self.task_agents.ask_user)
        self.gateway.hand_to_partner = self.task_agents.hand_to_partner
        self.gateway.whose_data = self.task_agents._whose_data
        if decision is None:
            decision = LexicalDecisionModel(self._decision_llm)
        self.decision = decision
        # Whether a later commission of a busy project session is a side
        # question, which is answered in a copy of the session meanwhile.
        judge = getattr(decision, "side_question", None)
        if judge is not None:
            self.task_agents.set_side_question_judge(judge)
        # Whether work told apart from what a busy member is at goes on with it all
        # the same, before another member is opened for it: one request of the small model.
        beside = getattr(decision, "goes_on_with", None)
        if beside is not None:
            self.task_agents.set_beside_judge(beside)
        # Where a new commission belongs, when its words neither name nor
        # clearly match what is there: one request of the small model.
        belongs = getattr(decision, "belongs_counted", None) or getattr(decision, "belongs", None)
        if belongs is not None:
            self.task_agents.set_orchestrator_judge(belongs)
        self.brain = TaskBrain(
            ledger=self.ledger,
            preferences=self.preferences,
            registry=self.registry,
            runner=self.runner,
            decision=self.decision,
            reporter=self.reporter,
            permission_store=self.permission_store,
            permissions=self.permissions,
            task_agents=self.task_agents,
            enabled=enabled,
            on_progress=on_progress,
            disk_gate=self.disk_gate,
        )
        # 1:1 channel-bound silent dialogue sessions (Messenger task agents).
        self.channels = ChannelService(
            ledger=self.ledger,
            paths=self.paths,
            task_agents=self.task_agents,
            gateway=self.gateway,
            space=self.space,
            memory_bridge=self.memory_bridge,
            usage_limit_store=self.usage_limit_store,
            enabled=enabled,
        )
        # External messaging channel bridge (ZMQ plugins, outbox, notes, seen-state).
        self.channel_adapter = ExternalChannelAdapter(
            ledger=self.ledger,
            paths=self.paths,
            channels=self.channels,
            memory_bridge=self.memory_bridge,
            downlink_pusher=downlink_pusher,
            prefilter_fn=channel_prefilter,
            default_character_provider=default_character_provider,
            governance=self.governance,
            shared_artifacts=self.shared_artifacts,
        )
        self.governance.set_hooks(
            on_owner_notify=self.channel_adapter.deliver_governance_notice,
            on_requester_wake=self.channel_adapter.wake_after_approval,
            on_budget_changed=self._on_governance_budget_changed,
        )
        self.task_agents.set_cross_session_hooks(
            memory_bridge=self.memory_bridge,
            governance=self.governance,
            deliver_dialogue_note=self.channels.deliver_session_note,
        )
        self.task_agents.set_dialogue_compacted_callback(self.channel_adapter.forget_seen_for_session)
        # Set when shutting down starts; the task finishes when it is done.
        self._shut_down = False
        # Changes of where a project works that are under way: kept so that they are carried through.
        self._changes: set[asyncio.Future[Any]] = set()
        # Held while a page's settings of a model are written: one request's going back does not undo another's.
        self._model_window_lock = asyncio.Lock()
        # Set by the first call that does work; see ``_first_use``.
        self._used = False
        # Set once the background cron loop has been kicked on an active event loop.
        self._cron_kicked = False
        # What goes through the git worktrees an earlier run left, once it was begun (``_first_use``).
        self._trees_looked_at: asyncio.Future[None] | None = None
        self._pr_worktree_watch: asyncio.Task[None] | None = None
        # What sweeps stale side-ask and unrecorded fork directories left by a killed host (``_first_use``).
        self._orphan_dirs_looked_at: asyncio.Future[None] | None = None
        self._shutdown_task: asyncio.Future[None] | None = None

    def _restart_report(self, commission: Commission) -> tuple[str, dict[str, Any]] | None:
        """Build the report for a commission an earlier host process left unfinished.

        It was failed when the ledger was opened. She is told along with her
        next turn (``passive``): nothing wakes her for it, so it costs no
        model call of its own. The HUD renders localized copy via ``ui_notice``
        with a single-language English fallback. Runs on the ledger thread.
        """
        from config.prompts.prompts_nekopower_brain import HOST_RESTART_FAILED_TEXT, TASK_AGENT_FAILED_FALLBACK_EN
        from nekopower.host.task_brain import _texts

        if commission.delivery == "silent":
            return None
        # What it had reported done by then, and nobody was told (``commissions.reported``).
        before = after(kept_of(commission.reported), "")["text"]
        llm_text = _texts(HOST_RESTART_FAILED_TEXT, commission.lang or "en")
        shown = TASK_AGENT_FAILED_FALLBACK_EN["hostRestart"]
        ui_notice = {
            "parts": [
                {
                    "key": "agent.hudNotice.taskFailed.hostRestart",
                    "fallback": shown,
                }
            ],
            **({"prefix_text": before, "joiner": "\n\n"} if before else {}),
        }
        return self.reporter.task_result_report(
            commission,
            before=before,
            channel=CHANNEL_PLUGIN if commission.route == "plugin" else CHANNEL_TASK_AGENT,
            success=False,
            summary=llm_text,
            shown=shown,
            ui_notice=ui_notice,
            detail=llm_text,
            error_message=shown,
            status="failed",
            source_kind=commission.route or "",
            source_name=commission.title,
            delivery_mode="passive",
        )

    def _on_commission_change(self, commission: Commission, previous: str | None) -> None:
        del previous
        # "For this session" lasts the whole commission: it ends when the
        # commission is done, has failed or is stopped. ``blocked`` does not
        # end it: the commission is taken up again where it stopped, with
        # what the user allowed (owner, 2026-11-13).
        if commission.status in ENDED_STATUSES - {"blocked"}:
            self.permissions.end_session(commission.id)
        # The desktop and the browser are given back as soon as a commission
        # is over or waits for the user: the user needs the desktop to
        # answer, and another commission may be waiting for its turn.
        if commission.status in ENDED_STATUSES or commission.status == "waiting_user":
            self.leases.release(commission.id)

    async def _outside_readable(self) -> bool:
        """Whether the user set reading outside the working directory to be allowed without asking.

        Only then does the task agent space look at a file out there that
        a note names as what it rests on.
        """
        return await self.permission_store.mode("outside_read") == "allow"

    async def _root_of(self, commission_id: str) -> str:
        """Return the commission a team is named after: the one no task agent started."""
        current = commission_id
        seen = {current}
        while True:
            commission = await self.ledger.get(current)
            parent = commission.parent_id if commission is not None else None
            if not parent or parent in seen:
                return current
            seen.add(parent)
            current = parent

    def _first_use(self) -> None:
        """Start sending reports left unsent by an earlier run of the host.

        Building the host does no work, so a sender given to the constructor
        is only started here, by the first call that does work. Reports
        written later start it themselves.

        Likewise what an earlier run left to be handed to sessions: the
        times task agents set for themselves that have not come, and the
        notes that were not handed over. Looked for here, in the
        background, and not at startup.
        """
        if self._shut_down:
            return
        if not self._used:
            self._used = True
            self.outbox.kick()
            self.wakes.kick()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # called with no loop running: looked at the next time the host is used with one
        if not self._cron_kicked:
            self._cron_kicked = True
            self.cron.kick()
            self.channel_adapter.kick_recovery()
            self._start_governance_reaper()
        if self._trees_looked_at is None:
            # Likewise the git worktrees an earlier run left: gone through in the
            # background (it runs git once for every repository a project is in),
            # as a task the task agents stop with the rest when the host shuts down.
            self._trees_looked_at = self.task_agents._tree_task(self._look_at_trees_left())
        if self._pr_worktree_watch is None:
            self._pr_worktree_watch = asyncio.create_task(
                self.task_agents.watch_pr_worktrees(repair_guard=self._pr_repair_guard)
            )
        if self._orphan_dirs_looked_at is None:
            # Sweep stale side-ask temp dirs and unrecorded fork directories left by an
            # earlier killed host process, in the background on first use (never at startup).
            self._orphan_dirs_looked_at = self.task_agents._tree_task(self._look_at_orphan_dirs_left())

    def _start_governance_reaper(self) -> None:
        """Start the host-managed periodic sweep for expired governance rows and shared artifacts."""
        if self._shut_down or getattr(self, "_governance_reap_task", None) is not None:
            return
        interval = max(60.0, float(settings.MESSENGER_GOVERNANCE_REAP_INTERVAL_SECONDS))

        async def _reap_loop() -> None:
            while not self._shut_down:
                try:
                    await asyncio.sleep(interval)
                except asyncio.CancelledError:
                    break
                if self._shut_down:
                    break
                try:
                    await self.governance.cleanup_expired()
                except asyncio.CancelledError:
                    break
                except Exception:  # noqa: BLE001 - governance cleanup failure must not skip artifact reaping
                    logger.warning("periodic governance cleanup failed", exc_info=True)
                if self._shut_down:
                    break
                try:
                    await self.shared_artifacts.reap_expired()
                except asyncio.CancelledError:
                    break
                except Exception:  # noqa: BLE001 - periodic cleanup must never kill host loop
                    logger.warning("periodic shared-artifacts reap failed", exc_info=True)
                if self._shut_down:
                    break
                try:
                    await self.channel_consolidator.run_due_channels()
                except asyncio.CancelledError:
                    break
                except Exception:  # noqa: BLE001 - periodic consolidation must never kill host loop
                    logger.warning("periodic channel consolidation failed", exc_info=True)

        self._governance_reap_task: asyncio.Task[None] | None = asyncio.ensure_future(_reap_loop())

    async def _deliver_consolidation_ui_notice(
        self, lanlan_name: str, body: str, source_label: str
    ) -> None:
        """Deliver a consolidation ``for_owner`` item as a silent HUD notice when NekoPower is OFF."""
        text = f"[{source_label}] {body}" if source_label else body
        await self.ledger.outbox_add(
            None,
            "notice",
            {
                "lanlan_name": lanlan_name,
                "text": text,
                "delivery_mode": "silent",
                "visibility": ["hud"],
                "reason": "channel_consolidation_for_owner",
            },
        )
        self.outbox.kick()

    async def _stop_governance_reaper(self) -> None:
        """Stop the periodic governance/shared-artifacts reaper task with a bounded wait before closing the ledger."""
        task = getattr(self, "_governance_reap_task", None)
        self._governance_reap_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                # Expected when cancelling the periodic reaper or hitting the bounded shutdown wait.
                pass
            except Exception:  # noqa: BLE001 - best-effort bounded shutdown stop
                pass

    async def _on_governance_budget_changed(self) -> None:
        """Wake both held-back channels and queued task agents when a budget or concurrency limit changes."""
        try:
            await self.channel_adapter.kick_pending_channels()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - channel wake failure must not skip task-agent limit refresh
            logger.warning("waking pending channels on governance budget change failed", exc_info=True)
        try:
            await self.task_agents.on_budget_changed()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - task-agent refresh failure must not propagate to governance commit
            logger.warning("refreshing task-agent concurrency limit on governance budget change failed", exc_info=True)

    async def _stop_pr_worktree_watch(self) -> None:
        task = self._pr_worktree_watch
        if task is None:
            return
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=_PR_WORKTREE_SHUTDOWN_WAIT_SECONDS)
        if not done:
            # Cancellation leaves any file operation holding its worktree reservation until it returns.
            logger.warning("PR worktree watch is still finishing after the host shutdown wait")
            return
        if not task.cancelled():
            task.result()

    async def _look_at_trees_left(self) -> None:
        try:
            found = await self.task_agents.reconcile_trees()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - they stay as they are, and are looked at when the host next starts
            logger.warning("going through the git worktrees an earlier run left failed", exc_info=True)
            return
        if found["removed"] or found["kept"]:
            logger.info(
                "git worktrees an earlier run left: %d removed, %d kept for the user",
                len(found["removed"]), len(found["kept"]),
            )

    async def _look_at_orphan_dirs_left(self) -> None:
        try:
            found = await self.task_agents.reconcile_orphan_dirs()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - non-fatal background cleanup; retried on next host run
            logger.warning("sweeping orphaned side-ask and fork directories failed", exc_info=True)
            return
        if found["side_ask_removed"] or found["fork_removed"]:
            logger.info(
                "orphaned task-agent directories removed: %d side-ask, %d unrecorded session/fork",
                len(found["side_ask_removed"]),
                len(found["fork_removed"]),
            )

    # -- what the main dialogue uses --------------------------------------

    async def dispatch(self, text: str, **kwargs: Any) -> Receipt:
        """Hand a sentence to the task brain; see ``TaskBrain.dispatch``."""
        self._first_use()
        return await self.brain.dispatch(text, **kwargs)

    async def query(self, text: str, **kwargs: Any) -> QueryAnswer:
        """Ask the task brain; see ``TaskBrain.query``."""
        self._first_use()
        return await self.brain.query(text, **kwargs)

    async def brief(self, **kwargs: Any) -> list[str]:
        """Return what is under way for a new session; see ``TaskBrain.brief``."""
        self._first_use()
        return await self.brain.brief(**kwargs)

    def start(self) -> None:
        """Begin sending reports an earlier run left unsent, if that has not begun yet.

        Every call that does work does this by itself; this is for a caller
        that only reads.
        """
        self._first_use()

    async def check_turn(self, **kwargs: Any) -> TurnCheck:
        """Check a turn in which she called no task tool; see ``TaskBrain.check_turn``."""
        self._first_use()
        return await self.brain.check_turn(**kwargs)

    async def complete_external_turn_check(self, **kwargs: Any) -> TurnCheck:
        """Finish an external turn check bounced back from main_server; see ``TaskBrain.complete_external_turn_check``."""
        self._first_use()
        return await self.brain.complete_external_turn_check(**kwargs)

    async def run_dialogue_turn(self, **kwargs: Any) -> DialogueTurnResult:
        """Run a bounded silent turn on the 1:1 Messenger task agent bound to a channel."""
        if self._shut_down:
            return DialogueTurnResult(ok=False, fallback=True, reason="host_shutting_down")
        self._first_use()
        return await self.channels.run_dialogue_turn(**kwargs)

    async def dialogue_capabilities(self, **kwargs: Any) -> dict[str, Any]:
        """Return read-only readiness and image-input capability for a channel's Messenger task agent."""
        if self._shut_down:
            return {"ready": False, "supports_images": False, "reason": "host_shutting_down"}
        return await self.channels.capabilities(**kwargs)

    # -- what the commission board uses -----------------------------------

    async def abort(
        self, commission_id: str, *, reason: str = "stopped", all_told: bool = False, run: int | None = None,
        unless_told_since: tuple[int, Collection[str]] | None = None,
    ) -> Commission | None:
        self._first_use()
        return await self.brain.abort(commission_id, reason=reason, all_told=all_told, run=run, unless_told_since=unless_told_since)

    async def tell(self, commission_id: str, text: str, **seen: Any) -> bool:
        """Pass a sentence of the user's on; ``seen_question`` as ``SteeringMixin.tell`` takes it."""
        self._first_use()
        return await self.brain.tell(commission_id, text, **seen)

    async def take_back(self, commission_id: str, seq: int) -> bool:
        """Take back a sentence the user said to a commission that its task agent has not heard (``SteeringMixin.take_back``)."""
        self._first_use()
        return await self.task_agents.take_back(commission_id, seq)

    async def was_taken_back(self, commission_id: str) -> None:
        """Put on record that the user took back a commission, which is stopped: of one that never began, its journal shows nothing."""
        await self.ledger.append_event(commission_id, "taken_back", {"all": True})

    async def run_of(self, commission_id: str, *, first: bool = False) -> int | None:
        """Return which run of a commission is the one under way, or the last (``Ledger.run_of``); None for none on record."""
        return await self.ledger.run_of(commission_id, first=first)

    async def give_to_builtin(self, commission_id: str) -> bool:
        """Have the built-in runtime take a commission that is stuck on the one it was asked to run in."""
        self._first_use()
        return await self.task_agents.give_to_builtin(commission_id)

    async def redirect(
        self,
        commission_id: str,
        text: str,
        *,
        spare_background_jobs: bool = True,
        **by: Any,
    ) -> bool:
        """Soft-interrupt a working task agent and redirect it in the same hot session."""
        self._first_use()
        return await self.task_agents.redirect(
            commission_id, text, spare_background_jobs=spare_background_jobs, **by
        )

    async def _request_on_record(self, number: str, *, commission_id: str | None = None) -> dict[str, Any] | None:
        """What came of a page's request that is on record: of which commission it is, the run that began with it, and whether it was taken."""
        found = await self.ledger.request_on_record(number, commission_id=commission_id)
        if found is None:
            return None
        # Neither what nobody was told after all, nor work that was over before any task agent was given it (for want of
        # room, or the host shutting down): it may be asked for again. (What was said to such work is still told, once it
        # is taken up again.)
        never_begun = commission_id is None and found["status"] in ENDED_STATUSES and found["started_at"] is None
        taken = not found["void"] and not never_begun
        return {"commission_id": found["commission_id"], "run": found["run"], "taken": taken}

    async def import_space_guides(
        self,
        source_path: str,
        *,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Silently import external Markdown reference guides into ``TaskAgentSpace``."""
        self._first_use()
        return await self.space.import_external_guides(source_path, project=project)

    async def ask_ephemeral(
        self,
        commission_id: str,
        question: str,
        *,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Run a zero-tool, non-persisted one-shot side-question on a live task agent."""
        if self._shut_down:
            raise HostShuttingDown("the host is shutting down")
        self._first_use()
        return await self.task_agents.ask_ephemeral(commission_id, question, timeout=timeout)

    async def side_ask(
        self,
        session_id: str,
        question: str,
        *,
        allow_tools: bool = False,
        timeout: float = 45.0,
        max_turns: int = 4,
    ) -> dict[str, Any]:
        """Answer a read-only side question against any active, idle, or archived session."""
        if self._shut_down:
            raise HostShuttingDown("the host is shutting down")
        self._first_use()
        return await self.task_agents.side_ask(
            session_id,
            question,
            allow_tools=allow_tools,
            timeout=timeout,
            max_turns=max_turns,
        )

    async def session_context(self, session_id: str) -> dict[str, Any] | None:
        """Return a 6-part token diagnostic breakdown for ``session_id``."""
        self._first_use()
        return await self.task_agents.context_breakdown(session_id)

    async def answer(
        self,
        commission_id: str,
        text: str,
        *,
        choice: str | None = None,
        question_id: str | None = None,
        selected: dict[str, list[str]] | None = None,
    ) -> bool:
        self._first_use()
        if is_approval_task_id(commission_id):
            q_id = approval_id_from_task_id(commission_id)
            if not q_id or (question_id is not None and question_id != q_id):
                return False
            try:
                resolved = await self.governance.resolve_approval_desktop(
                    q_id,
                    choice or text,
                    note=text if choice else "",
                )
            except ValueError:
                return False
            return resolved is not None
        return await self.brain.answer(commission_id, text, choice=choice, question_id=question_id, selected=selected)

    async def complete_deferred(self, commission_id: str) -> bool:
        self._first_use()
        return await self.brain.complete_deferred(commission_id)

    async def stop_waiting(self) -> int:
        """Drop what waits to be handed to sessions; returns how many. Part of a stop of everything.

        The notes sessions wrote to one another that were not handed over:
        after a stop none of them starts a turn. What a commission set for
        itself (a time to be woken at) goes with that commission as the
        stop ends it. See ``SessionWakes.stop_all``.
        """
        return await self.wakes.stop_all()

    @contextlib.asynccontextmanager
    async def stopping_everything(self) -> AsyncIterator[None]:
        """Keep sessions from being handed anything while everything is stopped. For the body that stops the commissions.

        What waits is dropped as this is entered. While the commissions
        are being stopped nothing is handed over, and what one of them
        wrote meanwhile (its call was on its way when the stop came) is
        dropped as this is left: none of it starts work after the stop.
        A failure to drop is logged and made up for before anything is
        handed over again (``SessionWakes.stop_all``).
        """
        self.wakes.hold()
        self.cron.hold()
        try:
            try:
                await self.wakes.stop_all()
            except Exception as exc:  # noqa: BLE001 - the commissions are stopped all the same
                logger.warning("dropping the notes that waited for sessions failed, to be made up for: %s", exc)
            yield
        finally:
            try:
                await self.wakes.stop_all()
            except Exception as exc:  # noqa: BLE001 - made up for before anything is handed over
                logger.warning("dropping the notes written during the stop failed, to be made up for: %s", exc)
            finally:
                # Before anything is handed over again: the pauses after starts that failed
                # go with the notes that were being tried again. What is written after the
                # stop is new, and is filed for at once.
                self.task_agents.forget_failed_starts()
                self.cron.release()
                self.wakes.release()

    # -- sessions ---------------------------------------------------------
    #
    # For whoever works with sessions as such (a screen that shows what a
    # commission used; one session asking another something): nothing in
    # this build calls these yet.

    async def usage(self, commission_id: str) -> dict[str, Any] | None:
        """Return what a commission has used, what it may, and what its model's sessions are managed for.

        ``TaskAgentManager.usage_of``, with ``window``: what
        ``ModelCapabilityStore.describe_window`` says of the model the
        commission's session is sent to (``TaskAgentManager.session_model``:
        its window, where a conversation is summed up, what was learned of
        it). None for an unknown commission.
        """
        self._first_use()
        usage = await self.task_agents.usage_of(commission_id)
        if usage is None:
            return None
        return {**usage, "window": await self._window_of(commission_id)}

    async def _window_of(self, commission_id: str) -> dict[str, Any] | None:
        """Return what the model a commission's session is sent to is managed for; None where that cannot be told."""
        try:
            config = await self.task_agents.model_of_commission(commission_id)
            if config and config.get("model"):
                return await self.model_capabilities.describe_window(config.get("base_url"), config.get("model"))
        except Exception:  # noqa: BLE001 - what was used is told all the same
            logger.warning("reading the window of the task agent model failed", exc_info=True)
        return None

    async def fork_session(self, session_id: str, *, name: str | None = None, upto: str | None = None) -> Any:
        """Make a session from another by copying what was said in it; see ``TaskAgentManager.fork_session``."""
        self._first_use()
        return await self.task_agents.fork_session(session_id, name=name, upto=upto)

    async def discard_fork(self, session_id: str) -> bool:
        """Remove what was said in a session that is a copy of another, now. Returns whether it is gone.

        For a copy that was made to ask something and has answered. Only
        a session of kind ``fork``; False while a commission is at work
        in it. Its working directory is the other session's and is not
        touched.
        """
        self._first_use()
        session = await self.ledger.get_session(session_id)
        if session is None or session.kind != "fork":
            return False
        return await self.space_keeper.clear_session(session_id)

    # -- the board of sessions --------------------------------------------
    #
    # For a page that shows the task agents by project and one that sets a
    # new one up. No route leads here yet; whoever adds one calls these.

    async def _task_agent_model_name(self) -> str | None:
        """Return the name of the model task agents use, and nothing else of it."""
        config = await self._task_agent_model()
        name = config.get("model") if config else None
        return str(name) if name else None

    async def board(
        self, project: str | None = None, lanlan_name: str | None = None, known_revision: str | None = None,
        *, outside: bool = True,
    ) -> dict[str, Any]:
        """Return the sessions by project, one card each; see ``nekopower/host/board.py``.

        ``project`` leaves one project's, ``lanlan_name`` one character's;
        without ``outside``, none is on it that the user goes on with from
        another program.
        With ``known_revision``, the revision a board had that the caller
        still holds, ``{"revision", "unchanged": True}`` comes back while
        nothing on it changed. Reads only: no model and no runtime is
        asked, and nothing is started.
        """
        return await self._board.view(project, lanlan_name, known_revision, outside=outside)

    # -- the journals of the sessions (``nekopower.host.journal``) ----------

    @property
    def journal(self) -> Any:
        """The journals of the sessions as a page reads them (``journal.reader.Journal``)."""
        if self._journal is None:
            from nekopower.host.journal.reader import Journal

            self._journal = Journal(self.ledger, self.task_agents.journal_texts, self.task_agents.session_dir_of)
        return self._journal

    @property
    def journal_search(self) -> Any:
        """Looks for words in what was said in the sessions (``journal.search.JournalSearch``)."""
        if self._journal_search is None:
            from nekopower.host.journal.search import JournalSearch

            self._journal_search = JournalSearch(self.ledger, self.paths.journal_search)
        return self._journal_search

    async def journal_hub(self) -> Any:
        """What pushes the changes of the journals to the pages that are open (``journal.stream.Hub``), started.

        Raises ``HostShuttingDown`` once the host is being shut down: none is
        started that nothing would close.
        """
        async with self._journal_hub_lock:
            if self._shut_down:
                raise HostShuttingDown("the host is shutting down: no journal is pushed")
            if self._journal_hub is None:
                from nekopower.host.journal import listing
                from nekopower.host.journal.stream import Hub

                self._first_use()
                hub = Hub(
                    self.ledger, self.journal, lambda ids: listing.rows(self, ids), self._question_of, self.reporter.nobody_sees
                )
                self.reporter.seen = hub.seen
                await hub.start()
                self._journal_hub = hub
                self.task_agents.journal_hub = hub
            return self._journal_hub

    async def _question_of(self, commission_id: str) -> dict[str, Any] | None:
        commission = await self.ledger.get(commission_id)
        if commission is None or commission.status != "waiting_user":
            return None
        return commission.question()

    async def _close_journal_hub(self) -> None:
        # Under the lock it is started under: one being started as the host shuts down is closed once it is.
        async with self._journal_hub_lock:
            hub, self._journal_hub = self._journal_hub, None
            self.task_agents.journal_hub = None
            if hub is not None:
                await hub.close()

    def _agency_takes_work(self) -> bool:
        """Whether work said in the agency is taken: not shut down, and NekoPower and its task agents switched on."""
        if self._shut_down:
            return False
        if self._enabled_switch is not None and not self._enabled_switch():
            return False
        return self._task_agents_enabled is None or bool(self._task_agents_enabled())

    def _move_journal_texts(self, commission_id: str, was: Any, now: Any) -> None:
        tasks = self.task_agents
        tasks.journal_texts.move(commission_id, lambda: (tasks.session_dir_of(was), tasks.session_dir_of(now)))

    async def _close_journal_search(self) -> None:
        if self._journal_search is not None:
            await self._journal_search.close()

    async def _close_journal_texts(self) -> None:
        # After the task agents: what their last events keep whole is handed over before this.
        self.task_agents.journal_texts.close()

    async def _rows_by_id(self, session_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        from nekopower.host.journal import listing

        self._first_use()
        return await listing.rows(self, session_ids)

    async def sessions_listing(self, *, archived: bool = False, before: int | None = None) -> dict[str, Any]:
        """Return a page of the rows of the sessions (``journal.listing.listing``). Reads only."""
        from nekopower.host.journal import listing

        self._first_use()
        return await listing.listing(self, archived=archived, before=before)

    async def search_journals(
        self, words: str, *, outside: bool = True, session_id: str | None = None, offset: int = 0
    ) -> dict[str, Any]:
        """Return the sessions in which ``words`` were said, each with where, and with who works in it.

        See ``JournalSearch.find``. ``who`` is what a page draws it by
        (``journal.listing.who``); ``theirs`` the row of a session the user
        has in another program and said nothing in here yet. Without
        ``outside`` nothing is told of what the user has in other programs.
        Reads only; no model is asked.
        """
        from nekopower.host.journal import listing

        self._first_use()
        # A task agent another one started, and a copy, are shown for as long as they are on it.
        board = await self.board(outside=outside)
        answer = await self.journal_search.find(
            words, outside=outside, on_board=listing.on_board(board), session=session_id, offset=offset
        )
        ids = [each["session"] for each in answer["found"]]
        who = await listing.who(self, ids, board)
        theirs = await self.outside.records.those([each for each in ids if each not in who]) if outside else {}
        found = [
            {**each, "who": who.get(each["session"]), "theirs": held.to_json() if (held := theirs.get(each["session"])) else None}
            for each in answer["found"]
            if each["session"] in who or each["session"] in theirs
        ]
        return {**answer, "found": found}

    async def pin_session(self, session_id: str, pinned: bool) -> dict[str, Any] | None:
        """Put on record that the user wants a task agent at the top of the list, or no more, by the session it works in now.

        None for any other: one that is no lasting task agent's (one another
        started, or a copy, is in the list only for as long as it is on the
        board), and one its task agent works in no longer. A page that asks
        for that one has not heard yet that it was recalled into another, or
        merged into somebody else, and means neither. Nor is one put at the
        top that was put away meanwhile: it would be there only once it is
        recalled, whoever does that.

        One that is there already stays where it stands among the pinned.
        Returns the row of it (``session``) as the list and the stream have
        it, read after this was written: a page takes it as any other row,
        by how new it is. None there for one that is shown nowhere by then.
        """
        now = self.ledger._clock()

        def work(conn: sqlite3.Connection) -> bool:
            agent = conn.execute("SELECT id, pinned_at, dismissed_at FROM agents WHERE session_id = ?", (session_id,)).fetchone()
            if agent is None or (pinned and agent["dismissed_at"] is not None):
                return False
            if (agent["pinned_at"] is not None) != pinned:
                conn.execute("UPDATE agents SET pinned_at = ? WHERE id = ?", (now if pinned else None, agent["id"]))
                self.ledger._session_changed(conn, session_id, "pinned_at")
            return True

        if not await self.ledger.run(work):
            return None
        return {"session": (await self._rows_by_id([session_id])).get(session_id)}

    async def mark_read(self, session_id: str, cursor: int) -> bool:
        """Put on record that the user read a session's journal as far as ``cursor``; False for a session not on record."""
        return await self.ledger.set_read_cursor(session_id, cursor)

    async def _project_folders(self) -> dict[str, str]:
        """Return which project each folder a project works in is."""
        projects = await self.space.list_projects(include_archived=False)
        return {str(project.workdir): project.name for project in projects if getattr(project, "workdir", None)}

    async def _at_work_in(self, runtime: str) -> bool:
        """Whether some session that runs in a runtime has something under way."""
        return await self.ledger.run(lambda conn: conn.execute(
            "SELECT 1 FROM sessions s JOIN commissions c ON c.session_id = s.id "
            "WHERE COALESCE(NULLIF(s.runtime, ''), s.wanted_runtime) = ? AND c.status IN ('queued', 'working', 'waiting_user') LIMIT 1",
            (runtime,),
        ).fetchone() is not None)

    async def commission_in_session(
        self, session_id: str, text: str, *, character: Callable[[], Awaitable[str | None]] | None = None, request: str = "",
        again: str = "",
    ) -> str:
        """File what the user said in the agency as a commission of one session, and start it. Returns its id.

        Raises ``LookupError`` for a session that is not on record, and
        ``ValueError`` with a code: ``session_busy`` while a commission is
        under way in it (the user says more to that one instead),
        ``not_taking_work`` for one that takes none (put away, or no more),
        ``switched_off`` while NekoPower or its task agents are switched off
        (nothing is filed; switched off before a task agent was given the
        work, what was filed is down as stopped, the ledger's rows being
        kept), ``too_long`` for more than a task agent is given
        whole (``AGENCY_COMMISSION_TEXT_MAX_TOKENS``; nothing is filed), and
        ``no_room`` where a disk it is to work on is too full (it is on
        record as failed, and she is not told: the user is, by this). No
        model is asked: its title is the beginning of what was said.

        One the user began in another program becomes a session of the host's
        own with this (``OutsideSessions.before_work``, with the codes it
        refuses it with), ``character``'s. ``request``: the number of the
        page's request, on record with the commission; ``again``: the entry of the
        journal it says once more, by its id, where a page tries again what did not get done.
        """
        self._first_use()
        if not self._agency_takes_work():
            raise ValueError("switched_off")

        # Seen to before anything becomes of a session of another program: what is not taken leaves it as it was.
        from config.nekopower_settings import AGENCY_COMMISSION_TEXT_MAX_TOKENS
        from utils.tokenize import acount_tokens

        if await acount_tokens(text) > AGENCY_COMMISSION_TEXT_MAX_TOKENS:
            raise ValueError("too_long")
        if await self.ledger.under_way_in([session_id]):
            raise ValueError("session_busy")

        async def whose() -> str | None:
            return await character() if character is not None else None

        await self.outside.before_work(session_id, whose)
        short_of_room = False

        async def room_to_work(commission: Any) -> bool:
            nonlocal short_of_room
            room = await self.brain.room_to_work(commission)
            short_of_room = not room
            return room

        try:
            commission_id = await self.task_agents.commission_in_session(
                session_id, text, still_wanted=self._agency_takes_work, room_to_work=room_to_work, request=request, again=again,
            )
        except ValueError as refused:
            if str(refused) == "not_taking_work" and not self._agency_takes_work():
                # Not taken because it was switched off meanwhile: said so, not as a session that takes none.
                raise ValueError("switched_off") from refused
            raise
        if short_of_room:
            raise ValueError("no_room")
        return commission_id

    async def team_tasks(self, session_id: str, known_revision: str | None = None) -> dict[str, Any] | None:
        """Return the task list the leader ``session_id`` shares with its team; see ``board.read_team_tasks``.

        The ``tasks.json`` in the leader's session directory, where
        ``start_team`` points the members of a team (``tree_work.py``), found
        as the leader's own runtime finds it (``session_dir_of``: after the
        data folder was moved by hand, where the session is now). The list
        stays while the leader's session is shared with a team; a private
        one starts anew with each commission. A session that is no
        project's leader has no team, and comes back with no tasks, as
        does a leader whose directory cannot be found.

        How each member's part stands is read from the ledger, not from
        the file: of each task the host keeps as a member's
        (``metadata.team_member``), ``metadata.team_state`` and, where what
        it changed was not merged, ``metadata.team_reason``
        (``board.member_state``). One read on the ledger's thread for all
        of them (``board.member_states``), none for a list without such
        tasks. A task whose member's commission is not on record has
        neither.

        With ``known_revision``, the revision of the list the caller still
        holds, ``{"revision", "unchanged": True}`` comes back while neither
        the file nor the ledger changed: nothing is read then. None when
        there is no such session. Reads only: no model and no runtime is
        asked, and nothing is written.
        """
        from nekopower.host.board import member_states, read_team_tasks
        from nekopower.runtime.tools.tasks import TASKS_FILENAME

        kept = await self.ledger.get_session(session_id)
        if kept is None:
            return None
        if kept.kind != "project":
            return {"tasks": [], "more": 0, "updated_at": None, "revision": None}
        # Taken before anything is read: a write that comes in between moves it for the next asking.
        mark = f"{self.ledger.instance}.{await self.ledger.changes()}"

        def read() -> dict[str, Any]:
            try:
                where = self.task_agents.session_dir_of(kept)
            except (OSError, ValueError):
                return {"tasks": [], "more": 0, "updated_at": None, "revision": None}
            return read_team_tasks(Path(where) / TASKS_FILENAME, known_revision, mark)

        found = await asyncio.to_thread(read)
        if found.get("unchanged"):
            return found
        members = [task["metadata"]["team_member"] for task in found["tasks"] if task["metadata"].get("team_member")]
        if members:
            states = await self.ledger.run(lambda conn: member_states(conn, members))
            for task in found["tasks"]:
                standing = states.get(task["metadata"].get("team_member") or "")
                if standing is None:
                    continue
                state, reason = standing
                task["metadata"]["team_state"] = state
                if reason:
                    task["metadata"]["team_reason"] = reason
        return found

    # -- the model each preset's sessions are sent to ------------------------
    #
    # For a page that sets them (``role_models.py``). No route leads here
    # yet; whoever adds one calls these.

    async def role_models(self, project: str | None = None) -> dict[str, Any]:
        """Return the model setting of every preset (globally or for ``project``), what it comes to, and selectable slots."""
        from nekopower.host.role_models import REQUIRED_CAPABILITIES, SlotUnavailable
        from nekopower.host.templates import NOT_FOR_CHILDREN

        self._first_use()
        roles = self.task_agents.role_models
        if project:
            global_settings, project_settings = await roles.store.snapshot(project)
        else:
            global_settings = await roles.store.all()
            project_settings = {}
        effective_settings = {**global_settings, **project_settings}
        presets = []
        for item in await self.templates(project):
            name = item["name"]
            presets.append(
                {
                    "preset": name,
                    "label": item["label"],
                    "source": item["source"],
                    "valid": item["valid"],
                    "setting": project_settings.get(name) if project else global_settings.get(name),
                    "global_setting": global_settings.get(name) if project else None,
                    "default": await self.task_agents.model_default_of(name, project),
                    "can_inherit": name not in NOT_FOR_CHILDREN,
                    # By the settings read above: one row says one state of them.
                    "in_effect": await roles.describe(name, project=project, settings=effective_settings),
                }
            )
        slots: list[dict[str, Any]] = []
        slots_error = None
        if roles.slots is not None:
            try:
                listed = await roles.slots.list()
            except SlotUnavailable as exc:
                listed, slots_error = [], exc.code
            slots = [
                {
                    "slot_id": item.slot_id,
                    "name": item.name,
                    "source": item.source,
                    "host_api": item.host_api,
                    "model": item.model or None,
                    "configured": item.configured,
                    "free": item.free,
                    "error_code": item.error_code,
                }
                for item in listed
                if set(REQUIRED_CAPABILITIES) <= set(item.capabilities)
            ]
        return {"project": project, "presets": presets, "slots": slots, "slots_error": slots_error}

    async def set_role_model(self, preset: str, value: str | None, *, project: str | None = None) -> dict[str, Any]:
        """Set the model a preset's new sessions are sent to (globally or for ``project``); returns ``role_models``."""
        from nekopower.host.role_models import INHERIT, REQUIRED_CAPABILITIES, SlotUnavailable
        from nekopower.host.templates import NOT_FOR_CHILDREN

        self._first_use()
        roles = self.task_agents.role_models
        if not isinstance(preset, str) or preset not in {item["name"] for item in await self.templates(project)}:
            raise ValueError("unknown_preset")
        if value == INHERIT:
            if preset in NOT_FOR_CHILDREN:
                raise ValueError("cannot_inherit")
        elif value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("bad_value")
            if roles.slots is None:
                raise ValueError("no_slots")
            try:
                listed = await roles.slots.list()
            except SlotUnavailable as exc:
                raise ValueError(exc.code) from None
            found = next((item for item in listed if item.slot_id == value), None)
            if found is None:
                raise ValueError("slot_not_found")
            if not set(REQUIRED_CAPABILITIES) <= set(found.capabilities):
                raise ValueError("capability_missing")
        await roles.store.put(preset, value, project=project)
        return await self.role_models(project=project)

    async def templates(self, project: str | None = None) -> list[dict[str, Any]]:
        """Return the presets a session can have, for a project or for none; see ``nekopower/host/templates.py``.

        One ``{"name", "label", "description", "avatar", "source",
        "read_only", "writes", "memory", "model", "runtime", "valid", "error"}``
        each, the built-in ones first. A template file that is wrong is
        listed with ``valid`` False and what is wrong with it.
        """
        listed = await asyncio.to_thread(self.templates_store.listing, project)
        return [item.to_json() for item in listed]

    async def draft_session(
        self, text: str, workdir: str | None = None, lanlan_name: str | None = None
    ) -> dict[str, str]:
        """Fill in the form of a new session from what the user wrote of it; see ``nekopower/host/drafts.py``.

        Returns ``{name, title, preset, duty, description, rules}``, or
        raises ``drafts.DraftError`` with a reason. One call of the
        summary model; nothing is made or written. ``workdir`` is the
        folder chosen for the session, of which names and sizes are read.
        ``lanlan_name`` is whose task agent it is to be: the form is the
        same for every character, and it is taken so that a caller need
        not know that.
        """
        from nekopower.host.drafts import draft_session

        del lanlan_name
        return await draft_session(self._decision_llm, self.templates_store, text, workdir)

    # -- what happened between sessions -----------------------------------
    #
    # For a screen that draws the task agents of a project as a group, with
    # the lines between them, and replays what they did (no route leads
    # here yet). Both only read the ledger; no model is called. See
    # ``nekopower/host/timeline.py`` for the kinds and the cursor.

    async def timeline(
        self,
        project: str | None = None,
        lanlan_name: str | None = None,
        after: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Return a page of what happened among sessions, in the order it happened.

        ``project`` / ``lanlan_name`` keep to one project, one character;
        neither, everything. ``after`` is the ``next`` of the page before,
        or the ``cursor`` of an entry; none starts from the beginning.
        ``limit`` entries at most (``TIMELINE_PAGE_ROWS`` when not given,
        at least one, never more than ``TIMELINE_PAGE_MAX_ROWS``). Returns
        ``{"entries", "next", "more", "latest"}``; see
        ``timeline.read_timeline``. A cursor that is not one raises
        ``ValueError``.
        """
        from config.nekopower_settings import TIMELINE_PAGE_MAX_ROWS, TIMELINE_PAGE_ROWS

        rows = TIMELINE_PAGE_ROWS if limit is None else max(1, min(int(limit), TIMELINE_PAGE_MAX_ROWS))
        page = await self.ledger.timeline(project=project, lanlan_name=lanlan_name, after=after, limit=rows)
        await self._shorten(page["entries"])
        return page

    async def timeline_start(self) -> dict[str, Any]:
        """Return where to begin reading the timeline for what happened lately: ``{"after", "latest", "before", "scene"}``.

        The timeline is handed out forwards from a cursor, and a page that
        opens wants the last stretch of it, not all there ever was.
        ``after`` is a cursor that stands ``CONSOLE_TIMELINE_RECENT_EVENT_ROWS``
        rows of the events and ``CONSOLE_TIMELINE_RECENT_MESSAGE_ROWS``
        messages before the end of what is on record (``""`` when that is
        the beginning: there is nothing before it to leave out);
        ``latest`` stands at the end. Good for any filter: a cursor is a
        place in the two tables, whatever is then kept of what follows it.
        ``before`` is how many entries come before ``after`` (as far as
        ``CONSOLE_TIMELINE_BEFORE_COUNT_MAX``) and ``scene``
        how the sessions stood there (``timeline.read_before``): a page that
        replays what follows knows who was at work already, and whether
        reading from the beginning would bring more than it keeps.
        """
        from config.nekopower_settings import (
            CONSOLE_TIMELINE_RECENT_EVENT_ROWS,
            CONSOLE_TIMELINE_RECENT_MESSAGE_ROWS,
            CONSOLE_TIMELINE_BEFORE_COUNT_MAX,
            CONSOLE_TIMELINE_SCENE_MAX_ROWS,
        )
        from nekopower.host.timeline import cursor, parse_cursor

        latest = (await self.ledger.timeline(project=None, lanlan_name=None, after=None, limit=0))["latest"]
        events, messages = parse_cursor(latest)
        events = max(0, events - CONSOLE_TIMELINE_RECENT_EVENT_ROWS)
        messages = max(0, messages - CONSOLE_TIMELINE_RECENT_MESSAGE_ROWS)
        after = cursor(events, messages) if events or messages else ""
        before = await self.ledger.timeline_before(
            after, limit=CONSOLE_TIMELINE_SCENE_MAX_ROWS, count_most=CONSOLE_TIMELINE_BEFORE_COUNT_MAX
        )
        return {"after": after, "latest": latest, **before}

    async def waits(self, project: str | None = None, lanlan_name: str | None = None) -> dict[str, Any]:
        """Return who waits for whom now: ``{"waits", "more"}``; see ``timeline.read_waits``.

        ``project`` keeps to the waits with one side in that project,
        ``lanlan_name`` to those of one character.
        """
        from config.nekopower_settings import WAITS_MAX_ROWS

        result = await self.ledger.waits(project=project, lanlan_name=lanlan_name, limit=WAITS_MAX_ROWS)
        await self._shorten(result["waits"])
        return result

    @staticmethod
    async def _shorten(items: list[dict[str, Any]]) -> None:
        """Cut the ``text`` of each item to ``TIMELINE_TEXT_MAX_TOKENS``, on a thread of its own.

        Not on the ledger's: counting tokens of a thousand long notes takes
        a good part of a second, and every write would wait for it.
        """
        from config.nekopower_settings import TIMELINE_TEXT_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        def shorten() -> None:
            for item in items:
                item["text"] = truncate_to_tokens(item["text"], TIMELINE_TEXT_MAX_TOKENS)

        await asyncio.to_thread(shorten)

    # -- what a page shows of one session, of the commissions, of the MCP tools --
    #
    # For the console (``app/agent_server/api_console.py``). All of them
    # only read, the two setters apart; no model is called.

    def _missing_transcript_reason(self, session: Session, path: Path) -> str:
        """Only probe another driver's receipt after local history was ruled out. Blocking."""
        try:
            return self.task_agents.external_transcript_reason(session, path.parent) or "empty"
        except OSError:
            raise ValueError("record_unreadable") from None

    def _console_transcript_location(self, session: Session) -> tuple[Path, str | None]:
        """Resolve the same nonempty plain or archived file for pages and search. Blocking."""
        from nekopower.host.paths import TRANSCRIPT_NAME
        from nekopower.runtime.transcript_io import resolve_transcript_path

        try:
            directory = Path(self.task_agents.session_dir_of(session))
            path = directory / TRANSCRIPT_NAME
            # A concurrent reopen/compress may swap the two formats between resolve and stat.
            for _ in range(2):
                resolved = resolve_transcript_path(directory)
                if resolved is None:
                    break
                try:
                    if resolved.stat().st_size > 0:
                        return path, None
                    break
                except FileNotFoundError:
                    continue
        except OSError:
            raise ValueError("record_unreadable") from None
        return path, self._missing_transcript_reason(session, path)

    async def transcript(
        self, session_id: str, before: int | None = None, limit: int | None = None, at: int | None = None
    ) -> dict[str, Any] | None:
        """Return a page of what was said in a session, for showing it to the user; None for an unknown session.

        ``{"readable": True, "entries": [...], "before": place | None}``:
        the ``limit`` entries before the place ``before`` in the order they
        were said (the last ones when ``before`` is None), and the place to
        pass for the page before this one (None at the beginning); see
        ``records.read_page`` for an entry. With ``at``, the one entry that
        begins there, within a larger cap. A session the built-in runtime
        keeps no record of comes back as ``{"readable": False, "reason":
        ...}``: ``"other_runtime"`` when another driver holds it (the original
        driver keeps its ``"dsh"`` wire code), ``"empty"`` when nothing was said
        in it yet or what was said was removed. Raises ``ValueError`` with
        a code: ``bad_place`` (no entry begins there), ``too_large`` (the
        one entry asked for is too large to show), ``record_unreadable``
        (the record is there and cannot be opened now).
        """
        from config import nekopower_settings as settings
        from nekopower.host import records

        kept = await self.ledger.get_session(session_id)
        if kept is None:
            return None

        path, reason = await asyncio.to_thread(self._console_transcript_location, kept)
        if reason is not None:
            return {"readable": False, "reason": reason, "entries": [], "before": None}
        try:
            if at is not None:
                entry = await asyncio.to_thread(
                    records.read_whole_entry,
                    path,
                    int(at),
                    entry_tokens=settings.CONSOLE_TRANSCRIPT_WHOLE_ENTRY_MAX_TOKENS,
                    max_bytes=settings.CONSOLE_TRANSCRIPT_WHOLE_ENTRY_MAX_BYTES,
                )
                return {"readable": True, "entries": [entry], "before": None}
            rows = settings.CONSOLE_TRANSCRIPT_PAGE_ENTRIES if limit is None else int(limit)
            page = await asyncio.to_thread(
                records.read_page,
                path,
                None if before is None else int(before),
                max(1, min(rows, settings.CONSOLE_TRANSCRIPT_PAGE_MAX_ENTRIES)),
                entry_tokens=settings.CONSOLE_TRANSCRIPT_ENTRY_MAX_TOKENS,
                scan_bytes=settings.CONSOLE_TRANSCRIPT_SCAN_MAX_BYTES,
            )
        except records.NoSuchPlace:
            raise ValueError("bad_place") from None
        except records.EntryTooLarge:
            raise ValueError("too_large") from None
        except records.RecordUnreadable:
            # There, and not to be opened now: not the same as nothing said.
            raise ValueError("record_unreadable") from None
        except records.RecordError:
            # Gone between the look and the read (cleaned, removed).
            reason = await asyncio.to_thread(self._missing_transcript_reason, kept, path)
            return {"readable": False, "reason": reason, "entries": [], "before": None}
        return {"readable": True, **page}

    async def search_transcript(self, session_id: str, query: str) -> dict[str, Any] | None:
        """Return where words occur in what was said in a session, for showing it to the user; None for an unknown session.

        ``{"readable": True, "hits": [...], "total", "whole"}`` as
        ``records.search_page`` says, the latest first; a hit is opened
        with ``transcript(session_id, at=hit["at"])``. A session the
        built-in runtime keeps no record of comes back as for
        ``transcript``. The search the task agents have of each other's
        records reads the same file. Raises ``ValueError`` with a code:
        ``bad_query`` (no words to look for), ``record_unreadable``.
        """
        from config import nekopower_settings as settings
        from nekopower.host import records

        if not isinstance(query, str) or not query.split():
            raise ValueError("bad_query")
        kept = await self.ledger.get_session(session_id)
        if kept is None:
            return None

        path, reason = await asyncio.to_thread(self._console_transcript_location, kept)
        if reason is not None:
            return {"readable": False, "reason": reason, "hits": [], "total": 0, "whole": True}
        try:
            found = await asyncio.to_thread(
                records.search_page,
                path,
                query,
                hits=settings.CONSOLE_TRANSCRIPT_SEARCH_HITS,
                excerpt_tokens=settings.CONSOLE_TRANSCRIPT_SEARCH_EXCERPT_TOKENS,
                max_bytes=settings.CONSOLE_TRANSCRIPT_SEARCH_MAX_BYTES,
            )
        except records.RecordUnreadable:
            raise ValueError("record_unreadable") from None
        except records.RecordError:
            reason = await asyncio.to_thread(self._missing_transcript_reason, kept, path)
            return {"readable": False, "reason": reason, "hits": [], "total": 0, "whole": True}
        return {"readable": True, **found}

    async def session_usage(self, session_id: str) -> dict[str, Any] | None:
        """Return what a session used over all its commissions, and what the commission it has in hand may; None for an unknown one.

        ``{"session": {requests, input, output, cache_read, cache_write,
        tokens, context_tokens}, "window": ..., "commission": ...}``:
        ``window`` what sessions of its model are managed for
        (``ModelCapabilityStore.describe_window``; None when its model
        cannot be told), ``commission`` what ``usage`` says of the
        commission it has in hand (``id``, ``used``, ``limit``, its own
        count). That is the one the board shows for it
        (``Ledger.board_rows``): of those under way in the session
        (``UNDER_WAY_STATUSES``), the one at work or waiting for the user
        before one that rests, and that before one that waits for its
        turn; the oldest of several. None for a session that has none in
        hand: one that is over is not held against a limit any more.
        """
        self._first_use()
        # What it has in hand and what that used, read at one moment: one that is done between
        # two reads is not shown with what it used as it stood before.
        found = await self.ledger.usage_in_hand(session_id)
        if found is None:
            return None
        kept, held, latest, standing = found
        in_hand = None
        # The window is the model's: told by the latest commission where none is in hand.
        window = await self._window_of(latest.id) if latest is not None else None
        if held is not None:
            usage = await self.task_agents.usage_view(held, standing, kept)
            in_hand = {
                "id": held.id,
                "title": held.title,
                "status": "resting" if held.resting else held.status,
                "used": usage["used"],
                "limit": usage["limit"],
                "own": usage["commission"],
            }
        return {
            "session": {
                "requests": kept.requests,
                "input": kept.tokens_in,
                "output": kept.tokens_out,
                "cache_read": kept.tokens_cache_read,
                "cache_write": kept.tokens_cache_write,
                "tokens": kept.tokens,
                "context_tokens": kept.context_tokens,
            },
            "window": window,
            "commission": in_hand,
        }

    async def commissions(
        self,
        statuses: tuple[str, ...] | None = None,
        project: str | None = None,
        days: float | None = None,
        limit: int | None = None,
        *,
        outside: bool = True,
    ) -> dict[str, Any]:
        """Return the commissions for a page that lists them, the newest first: ``{"commissions", "more"}``.

        Those under way (``UNDER_WAY_STATUSES``; one that is stuck is
        over), and those that last changed within ``days`` days
        (``CONSOLE_COMMISSIONS_DAYS`` when not given; 0 or less: however
        long ago). ``statuses`` keeps to those in one of them; ``project``
        to those of one project (``""`` for those of none). ``limit`` of
        those that are over at most (``CONSOLE_COMMISSIONS_ROWS`` when not
        given, never more than ``CONSOLE_COMMISSIONS_MAX_ROWS``), besides
        those under way, which are all listed; ``more`` says some were left
        out, or that so many were looked through for a project that the
        look stopped (``CONSOLE_COMMISSIONS_SCAN_ROWS``). Without
        ``outside``, none is among them that was done in a session of
        another program. A status
        is the one a commission is shown with: one that rests is among
        those that rest and not among those at work. Each is ``{"id",
        "title", "status", "reason", "result", "source", "route",
        "project", "lanlan_name", "parent_id",
        "session_id", "session", "runtime", "plugin_id", "entry_id",
        "created_at", "started_at", "ended_at", "updated_at", "usage",
        "ask"}``: ``status`` says ``resting`` for one that rests;
        ``session`` is ``{"name", "kind", "preset", "title"}`` of the
        session it is worked on in (None for one a plugin does, or not
        handed over yet); ``usage`` its requests and tokens, those of the
        task agents it started counted in; ``ask`` what it asks the user
        while it waits for an answer, whole. Texts are cut to
        ``TIMELINE_TEXT_MAX_TOKENS``.
        """
        import time

        from config import nekopower_settings as settings
        from nekopower.host.ledger import UNDER_WAY_STATUSES

        rows = settings.CONSOLE_COMMISSIONS_ROWS if limit is None else int(limit)
        rows = max(1, min(rows, settings.CONSOLE_COMMISSIONS_MAX_ROWS))
        span = settings.CONSOLE_COMMISSIONS_DAYS if days is None else float(days)
        wanted = None if statuses is None else frozenset(statuses)

        def kept(item: Commission) -> bool:
            # By what the page shows it as: one that rests is not among those "at work".
            shown = "resting" if item.resting else item.status
            if wanted is not None and shown not in wanted:
                return False
            return project is None or (item.project or "") == project

        # Queued, at work, waiting for the user. One that is stuck is over until somebody takes
        # it up again: it is listed like the others that are over, while it is recent enough.
        under_way = await self.ledger.select(statuses=tuple(UNDER_WAY_STATUSES))
        criteria: dict[str, Any] = {}
        if span > 0:
            criteria["updated_since"] = time.time() - span * 86400.0
        if wanted is not None:
            # What the ledger can keep to by itself. It knows of none that "rests": those are at
            # work as it has it, and so among the ones under way, which were all read above and
            # are told apart here.
            criteria["statuses"] = tuple(sorted(wanted))
        # The ledger cuts off before anything is looked at here. So it is asked for as many as
        # are wanted only when nothing is left to look at; kept to a project, they are looked
        # through first and cut afterwards: one of a project with hundreds of another's filed
        # after it is found all the same.
        looked_at_here = project is not None or not outside
        reach = settings.CONSOLE_COMMISSIONS_SCAN_ROWS if looked_at_here else rows + 1 + len(under_way)
        read = await self.ledger.select(limit=reach, **criteria)
        # Read a moment apart: of one that is in both, what the later read says holds, so one
        # that was answered or ended between the two is not listed as it stood before.
        latest = {item.id: item for item in [*under_way, *read]}
        left_off = frozenset() if outside else await self.outside.records.elsewhere(latest)
        ordered = sorted((item for item in latest.values() if item.id not in left_off and kept(item)), key=lambda item: item.created_at, reverse=True)
        # Those under way are all listed, however many and however old: one that waits for the
        # user is answered from this list. The limit is for those that are over. One more of
        # them than asked for was read: what is left over says there is more. So does a look
        # that went as far as it may: what lies beyond it was not looked at.
        over = [item for item in ordered if item.status not in UNDER_WAY_STATUSES]
        more = len(over) > rows or (looked_at_here and len(read) >= reach)
        left_out = {item.id for item in over[rows:]}
        queued_most = settings.CONSOLE_COMMISSIONS_QUEUED_MAX
        if queued_most is not None:
            # Those waiting for their turn, the newest first, as many as may be listed.
            queued = [item for item in ordered if item.status == "queued"]
            more = more or len(queued) > queued_most
            left_out |= {item.id for item in queued[max(0, queued_most) :]}
        listed = [item for item in ordered if item.id not in left_out]

        sessions = await self.ledger.get_sessions(item.session_id for item in listed if item.session_id)

        def session_of(item: Commission) -> dict[str, Any] | None:
            session = sessions.get(item.session_id or "")
            if session is None:
                return None
            return {"name": session.name, "kind": session.kind, "preset": session.preset, "title": session.title}

        out = [
            {
                "id": item.id,
                "title": item.title,
                "status": "resting" if item.resting else item.status,
                "reason": item.status_reason or "",
                "result": item.result_summary or "",
                "source": item.source,
                "route": item.route,
                "project": item.project,
                "lanlan_name": item.lanlan_name,
                "parent_id": item.parent_id,
                "session_id": item.session_id,
                "session": session_of(item),
                "runtime": item.runtime,
                "plugin_id": item.plugin_id,
                "entry_id": item.entry_id,
                "created_at": item.created_at,
                "started_at": item.started_at,
                "ended_at": item.ended_at,
                "updated_at": item.updated_at,
                "usage": {"requests": item.requests, "tokens": item.tokens},
                "ask": item.question() if item.status == "waiting_user" else None,
            }
            for item in listed
        ]

        def shorten() -> None:
            from utils.tokenize import truncate_to_tokens

            for row in out:
                for name in ("title", "reason", "result"):
                    row[name] = truncate_to_tokens(row[name], settings.TIMELINE_TEXT_MAX_TOKENS)

        await asyncio.to_thread(shorten)
        return {"commissions": out, "more": more}

    async def _commission_landed_files(self, commission_id: str) -> list[dict[str, Any]]:
        """Return the ``files`` list recorded on the latest ``landed`` event for ``commission_id``."""

        def work(conn: Any) -> list[dict[str, Any]]:
            row = conn.execute(
                "SELECT payload FROM events WHERE commission_id = ? AND type = 'landed' ORDER BY seq DESC LIMIT 1",
                (commission_id,),
            ).fetchone()
            if row is None or not row["payload"]:
                return []
            try:
                loaded = json.loads(row["payload"])
            except ValueError:
                return []
            files = loaded.get("files") if isinstance(loaded, dict) else None
            return [dict(item) for item in files if isinstance(item, dict)] if isinstance(files, list) else []

        return await self.ledger.run(work)

    async def _commission_artifact_entries(
        self, commission_id: str, archive: Any | None = None
    ) -> list[dict[str, Any]]:
        """Return serialized ``media_artifacts`` metadata from archive or outbox fallback."""
        if archive is not None and getattr(archive, "artifacts", ()):
            return [dict(item) for item in archive.artifacts if isinstance(item, dict)]
        return await self.ledger.get_commission_outbox_artifacts(commission_id)

    async def _handed_over_before(self, commission_id: str) -> dict[str, list[dict[str, Any]]]:
        """Return what a commission handed over with all of its ends, by id, as it was put on record then: the latest first, each place once."""

        def work(conn: Any) -> list[str]:
            return [
                made
                for (made,) in conn.execute(
                    "SELECT json_extract(payload, '$._made') FROM events WHERE commission_id = ? AND type = 'status' "
                    "AND json_valid(payload) AND json_extract(payload, '$._made') IS NOT NULL ORDER BY seq DESC",
                    (commission_id,),
                )
            ]

        def by_id(ends: list[str]) -> dict[str, list[dict[str, Any]]]:
            found: dict[str, dict[tuple[Any, Any], dict[str, Any]]] = {}
            for made in ends:
                for at, item in enumerate(json.loads(made)):
                    if isinstance(item, dict):
                        found.setdefault(self._artifact_id_for(at, item), {}).setdefault((item.get("path"), item.get("sha256")), item)
            return {artifact_id: list(places.values()) for artifact_id, places in found.items()}

        # Neither the ledger nor the loop waits while a long history is taken apart.
        return await asyncio.to_thread(by_id, await self.ledger.run(work))

    async def _artifact_stands(self, entry: dict[str, Any], allowed_roots: list[Path]) -> bool:
        """Return whether something a commission handed over can still be had from where it was put.

        An image is read for that. A file may be large, and this is asked for
        time and again: of one, only whether it is there, and as large as it was.
        """
        from nekopower.host import handed_files
        from nekopower.host.media_artifacts import SUPPORTED_MEDIA_MIMES, aread_validated_media_artifact

        if handed_files.is_file_entry(entry):
            return await asyncio.to_thread(handed_files.file_stands, entry, allowed_roots)
        loaded = await aread_validated_media_artifact(entry, allowed_roots=allowed_roots)
        return loaded is not None and loaded[1].mime in SUPPORTED_MEDIA_MIMES

    def _commission_artifact_roots_sync(self, commission: Commission, session: Any | None) -> list[Path]:
        """Build explicit approved filesystem roots for reading a commission's media artifacts."""
        roots: list[Path] = []
        has_session_dir = False
        has_workdir = False
        if commission.session_dir:
            roots.append(Path(commission.session_dir) / "outputs")
            has_session_dir = True
        if commission.workdir:
            roots.append(Path(commission.workdir))
            has_workdir = True
        if session is not None:
            if getattr(session, "session_dir", None):
                roots.append(Path(session.session_dir) / "outputs")
                has_session_dir = True
            if getattr(session, "workdir", None):
                roots.append(Path(session.workdir))
                has_workdir = True
        if not has_session_dir or not has_workdir:
            try:
                if not has_session_dir:
                    roots.append(self.paths.session_dir(commission.id, commission.project) / "outputs")
                if not has_workdir:
                    roots.append(self.paths.work_dir(commission.id, commission.project))
            except ValueError:
                # Unsafe commission id/project path segments: fall back to already-recorded explicit roots only.
                logger.debug("commission %s: skipping derived artifact roots due to invalid path segments", commission.id)
        return roots

    async def _commission_artifact_roots(self, commission: Commission) -> list[Path]:
        """``_commission_artifact_roots_sync``, with where the sessions it was with before put what they hand over."""

        def before(conn: Any) -> list[str]:
            return [str(was) for (was,) in conn.execute(
                "SELECT DISTINCT json_extract(payload, '$.from') FROM events WHERE commission_id = ? "
                "AND type = 'moved_to_session' AND json_valid(payload)", (commission.id,),
            )]

        session = await self.ledger.get_session(commission.session_id) if commission.session_id else None
        earlier = [await self.ledger.get_session(was) for was in await self.ledger.run(before)]

        def work() -> list[Path]:
            roots = self._commission_artifact_roots_sync(commission, session)
            for kept in earlier:
                # One whose directory cannot be told has none to read from.
                with contextlib.suppress(OSError, ValueError):
                    if kept is not None:
                        roots.append(Path(self.task_agents.session_dir_of(kept)) / "outputs")
            return roots

        return await asyncio.to_thread(work)

    @staticmethod
    def _artifact_id_for(index: int, entry: dict[str, Any]) -> str:
        """``media_artifacts.artifact_id``."""
        from nekopower.host.media_artifacts import artifact_id

        return artifact_id(index, entry)

    async def commission_detail(self, commission_id: str) -> dict[str, Any] | None:
        """Return full read-only detail for one commission, including archived full_result."""
        from nekopower.host.reports import page_question

        commission = await self.ledger.get(commission_id)
        if commission is None:
            return None
        archive = await self.ledger.get_commission_archive(commission_id)
        familiar = await self.familiar_of(commission_id) if commission.route == "task_agent" else None
        landed_files = await self._commission_landed_files(commission_id)
        artifacts = await self._commission_artifact_entries(commission_id, archive)
        pending_question = commission.question() if commission.status == "waiting_user" else None
        has_plan = bool(archive is not None and archive.plan_copy is not None) or bool(
            isinstance(pending_question, dict)
            and pending_question.get("plan_approval")
            and str(pending_question.get("plan_text") or "").strip()
        )
        has_diff = bool(archive is not None and archive.diff_relpath)
        full_result = (
            archive.full_result
            if archive is not None and archive.full_result is not None
            else (commission.result_summary or "")
        )
        full_result_truncated = bool(archive.full_result_truncated) if archive is not None else False
        return {
            "id": commission.id,
            "status": "resting" if commission.resting else commission.status,
            "title": commission.title,
            "dispatch_text": commission.dispatch_text,
            "user_text": commission.user_text,
            "full_result": full_result,
            "full_result_truncated": full_result_truncated,
            "status_reason": commission.status_reason or "",
            # ``{"wanted", "reason"}`` of one that could not start in the runtime it was asked to
            # run in, which the built-in one can be given (``give_to_builtin``); None for any other.
            "stuck_on_runtime": await self.task_agents.stuck_on_runtime(commission),
            "session_id": commission.session_id,
            "parent_id": commission.parent_id,
            "project": commission.project,
            "lanlan_name": commission.lanlan_name,
            "route": commission.route,
            "source": commission.source,
            "runtime": commission.runtime,
            "plugin_id": commission.plugin_id,
            "entry_id": commission.entry_id,
            "familiar": familiar,
            "usage": {
                "requests": commission.requests,
                "tokens": commission.tokens,
                "input": commission.tokens_in,
                "output": commission.tokens_out,
                "cache_read": commission.tokens_cache_read,
                "cache_write": commission.tokens_cache_write,
                "tokens_in": commission.tokens_in,
                "tokens_out": commission.tokens_out,
                "tokens_cache_read": commission.tokens_cache_read,
                "tokens_cache_write": commission.tokens_cache_write,
                "allowed": commission.usage_allowed,
            },
            "ask": page_question(pending_question, commission.lang or "en") if pending_question is not None else None,
            # What the user said to it and its task agent was not told, of one that is over or stuck: told as that
            # goes on, or (done) not any more.
            "untold": [
                # (An answer in the user's words, and not as the task agent would be told it.)
                {"text": ((row.more.get("raw") or {}).get("shown") or {}).get("said") or row.text, "said_at": row.created_at}
                for row in await self.ledger.to_tell_unsaid(commission_id)
            ],
            # And, by the rows that show it, what the user said to one under way and its task agent does not have yet.
            "unheard": await self.ledger.unheard(commission_id),
            "has_plan": has_plan,
            "has_diff": has_diff,
            "landed_files": landed_files,
            "artifact_count": len(artifacts),
            "created_at": commission.created_at,
            "started_at": commission.started_at,
            "ended_at": commission.ended_at,
            "updated_at": commission.updated_at,
        }

    async def commission_events(
        self, commission_id: str, *, after: int = 0, limit: int | None = None
    ) -> dict[str, Any] | None:
        """Return paginated ledger events for ``commission_id`` directly from ``Ledger.events``."""
        from config.nekopower_settings import (
            COMMISSION_EVENTS_DEFAULT_LIMIT,
            COMMISSION_EVENTS_MAX_LIMIT,
        )

        commission = await self.ledger.get(commission_id)
        if commission is None:
            return None
        page_limit = (
            COMMISSION_EVENTS_DEFAULT_LIMIT
            if limit is None
            else max(1, min(int(limit), COMMISSION_EVENTS_MAX_LIMIT))
        )
        start_after = max(0, int(after))
        rows = await self.ledger.events(commission_id, after=start_after, limit=page_limit + 1)
        has_more = len(rows) > page_limit
        page = rows[:page_limit]
        items = [
            {"seq": item.seq, "kind": item.type, "ts": item.ts, "payload": item.payload}
            for item in page
        ]
        next_after = page[-1].seq if page else start_after
        return {"items": items, "next_after": next_after, "has_more": has_more}

    async def commission_diff(
        self, commission_id: str, *, file: str | None = None
    ) -> dict[str, Any] | None:
        """Return landed diff file list or one file's unified patch for ``commission_id``.

        Raises ``ValueError("bad_path")`` for unsafe ``file`` paths and
        ``LookupError("no_diff_file")`` when a requested file patch is missing.
        """
        from nekopower.host.commission_archive import read_diff_snapshot_sync, validate_diff_relpath
        from nekopower.host.ledger import TREE_STATES_WAITING, UNDER_WAY_STATUSES

        commission = await self.ledger.get(commission_id)
        if commission is None:
            return None
        rel: str | None = None
        if file is not None:
            rel = validate_diff_relpath(file)
            if rel is None:
                raise ValueError("bad_path")
        archive = await self.ledger.get_commission_archive(commission_id)
        session = await self.ledger.get_session(commission.session_id) if commission.session_id else None

        if archive is None or not archive.diff_relpath:
            if commission.route != "task_agent":
                reason = "not_task_agent"
            elif session is not None and session.seat != "tree":
                reason = "no_worktree_baseline"
            elif commission.status in UNDER_WAY_STATUSES:
                reason = "not_landed_yet"
            else:
                waiting_trees = await self.ledger.trees(
                    commission_id=commission_id, states=TREE_STATES_WAITING
                )
                if not waiting_trees and commission.session_id:
                    session_trees = await self.ledger.trees(
                        session_id=commission.session_id, states=TREE_STATES_WAITING
                    )
                    waiting_trees = [
                        item for item in session_trees if item.commission_id in (None, "", commission_id)
                    ]
                if waiting_trees or await self.ledger.awaits_project_pr(commission_id):
                    reason = "pending_landing"
                elif await self._commission_landed_files(commission_id):
                    reason = "snapshot_missing"
                else:
                    reason = "no_changes"
            if rel is not None:
                raise LookupError(reason)
            return {"available": False, "reason": reason, "files": [], "truncated": False}

        def _read_snapshot() -> dict[str, Any] | None:
            candidates: list[Path] = []
            if session is not None:
                try:
                    resolved_dir = Path(self.task_agents.session_dir_of(session))
                    candidates.append(resolved_dir)
                except ValueError:
                    logger.debug("commission %s: skipping invalid session_dir_of target", commission_id)
            if commission.session_dir:
                cand = Path(commission.session_dir)
                if cand not in candidates:
                    candidates.append(cand)
            if session is not None and session.session_dir:
                cand = Path(session.session_dir)
                if cand not in candidates:
                    candidates.append(cand)
            if session is None:
                try:
                    cand = self.paths.session_dir(commission.id, commission.project)
                    if cand not in candidates:
                        candidates.append(cand)
                except ValueError:
                    logger.debug("commission %s: skipping derived session_dir due to invalid path segments", commission_id)
            for candidate in candidates:
                found = read_diff_snapshot_sync(candidate, archive.diff_relpath)
                if found is not None:
                    return found
            return None

        snapshot = await asyncio.to_thread(_read_snapshot)
        if snapshot is None:
            if rel is not None:
                raise LookupError("expired_or_removed")
            return {"available": False, "reason": "expired_or_removed", "files": [], "truncated": False}

        if rel is None:
            return {
                "available": True,
                "reason": "",
                "files": snapshot.get("files") or [],
                "truncated": bool(snapshot.get("truncated", False)),
            }

        patches = snapshot.get("patches")
        entry = patches.get(rel) if isinstance(patches, dict) else None
        if not isinstance(entry, dict):
            raise LookupError("no_diff_file")
        raw_size = entry.get("size_bytes")
        return {
            "path": rel,
            "patch": str(entry.get("patch") or ""),
            "truncated": bool(entry.get("truncated", False)),
            "omitted_by_budget": bool(entry.get("omitted_by_budget", False)),
            "binary": bool(entry.get("binary", False)),
            "size_bytes": None if raw_size is None else int(raw_size),
        }

    async def commission_plan(self, commission_id: str) -> dict[str, Any] | None:
        """Return active plan-approval ``pending_question.plan_text`` when waiting, else archived plan copy."""
        from config.nekopower_settings import COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES
        from nekopower.host.commission_archive import truncate_utf8_bytes

        commission = await self.ledger.get(commission_id)
        if commission is None:
            return None
        if commission.status == "waiting_user":
            question = commission.question()
            if isinstance(question, dict) and question.get("plan_approval"):
                raw_plan = question.get("plan_text")
                if isinstance(raw_plan, str) and raw_plan.strip():
                    bounded, cut = truncate_utf8_bytes(raw_plan, COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES)
                    return {
                        "available": True,
                        "content": bounded,
                        "truncated": cut,
                        "approved_at": None,
                    }
        archive = await self.ledger.get_commission_archive(commission_id)
        if archive is not None and archive.plan_copy is not None:
            return {
                "available": True,
                "content": archive.plan_copy,
                "truncated": bool(archive.plan_truncated),
                "approved_at": archive.plan_approved_at,
            }
        return {"available": False, "content": "", "truncated": False, "approved_at": None}

    async def commission_artifacts(self, commission_id: str) -> dict[str, Any] | None:
        """Return what ``commission_id`` handed over last, and whether each of it can still be had, from there or where an end before left it."""
        from urllib.parse import quote

        from nekopower.host import handed_files

        commission = await self.ledger.get(commission_id)
        if commission is None:
            return None
        archive = await self.ledger.get_commission_archive(commission_id)
        entries = await self._commission_artifact_entries(commission_id, archive)
        if not entries:
            return {"items": []}
        allowed_roots = await self._commission_artifact_roots(commission)
        items: list[dict[str, Any]] = []
        before: dict[str, list[dict[str, Any]]] | None = None
        for idx, entry in enumerate(entries):
            artifact_id = self._artifact_id_for(idx, entry)
            exists = await self._artifact_stands(entry, allowed_roots)
            if not exists:
                # Asked for once, for all of them.
                if before is None:
                    before = await self._handed_over_before(commission_id)
                for earlier in before.get(artifact_id, []):
                    if await self._artifact_stands(earlier, allowed_roots):
                        exists = True
                        break
            items.append(
                {
                    "artifact_id": artifact_id,
                    "name": str(entry.get("filename") or "image"),
                    "mime": str(entry.get("mime") or ""),
                    "size_bytes": int(entry.get("size_bytes") or 0),
                    "caption": str(entry.get("alt") or ""),
                    "width": int(entry.get("width") or 0) or None,
                    "height": int(entry.get("height") or 0) or None,
                    "exists": exists,
                    # (Of any other file there is no content to ask for: ``commission_artifact_view``.)
                    "preview_url": (
                        f"/console/commissions/{quote(commission.id, safe='')}"
                        f"/artifacts/{quote(artifact_id, safe='')}/content"
                    ) if not handed_files.is_file_entry(entry) or entry.get("mime") == handed_files.PDF_MIME else None,
                }
            )
        return {"items": items}

    async def _artifact_candidates(
        self, commission_id: str, artifact_id: str
    ) -> AsyncIterator[tuple[dict[str, Any], list[Path]]]:
        """Go through what a commission handed over by that id, the latest first, each with the directories it may be read from.

        The journal shows a thing with the end it came with, whatever was
        handed over since. The same one may have been handed over twice, from
        two places: whichever is there still will do. The ends before the last
        are looked up only once whoever goes through them gets there.
        """
        commission = await self.ledger.get(commission_id)
        if commission is None:
            return
        archive = await self.ledger.get_commission_archive(commission_id)
        entries = await self._commission_artifact_entries(commission_id, archive)
        roots = await self._commission_artifact_roots(commission)
        # The last of them is on record twice: it is looked at once.
        seen: set[tuple[Any, Any]] = set()
        for at, entry in enumerate(entries):
            if self._artifact_id_for(at, entry) == artifact_id:
                seen.add((entry.get("path"), entry.get("sha256")))
                yield entry, roots
        for entry in (await self._handed_over_before(commission_id)).get(artifact_id, []):
            if (entry.get("path"), entry.get("sha256")) not in seen:
                yield entry, roots

    async def commission_artifact_content(
        self, commission_id: str, artifact_id: str
    ) -> tuple[bytes, str, str] | None:
        """Read and re-validate one image or PDF a commission handed over, strictly inside its own directories.

        Of any other file a page has ``commission_artifact_view``, and never the file.
        """
        from nekopower.host import handed_files
        from nekopower.host.media_artifacts import SUPPORTED_MEDIA_MIMES, aread_validated_media_artifact

        async for entry, roots in self._artifact_candidates(commission_id, artifact_id):
            if handed_files.is_file_entry(entry):
                if entry.get("mime") != handed_files.PDF_MIME:
                    continue
                read = await asyncio.to_thread(handed_files.read_handed_file, entry, allowed_roots=roots)
                if not isinstance(read, str) and read[1] == "pdf":
                    return read[0], handed_files.PDF_MIME, str(entry.get("filename") or "")
                continue
            loaded = await aread_validated_media_artifact(entry, allowed_roots=roots)
            if loaded is not None and loaded[1].mime in SUPPORTED_MEDIA_MIMES:
                data, artifact = loaded
                return data, artifact.mime, artifact.filename
        return None

    async def commission_artifact_view(self, commission_id: str, artifact_id: str) -> dict[str, Any] | None:
        """Return what a page shows of a file a commission handed over (``handed_files.view_of``); None for no such file.

        Of one that is not there any more, or is another one by now, ``{"kind":
        "closed", "why": "gone" | "changed"}``, and ``"broken"`` of one that is
        there and cannot be read; of several, that one is there still goes
        before that another is not.
        """
        from nekopower.host import handed_files
        from nekopower.host.media_artifacts import aread_validated_media_artifact

        def look(entry: dict[str, Any], roots: list[Path]) -> dict[str, Any] | str:
            read = handed_files.read_handed_file(entry, allowed_roots=roots)
            return read if isinstance(read, str) else handed_files.view_of(str(entry.get("filename") or ""), *read)

        whys: set[str] = set()
        async for entry, roots in self._artifact_candidates(commission_id, artifact_id):
            if not handed_files.is_file_entry(entry):
                # An image is asked for this way where it could not be fetched as one.
                if await aread_validated_media_artifact(entry, allowed_roots=roots) is not None:
                    return {"kind": "picture"}
                whys.add("gone")
                continue
            found = await asyncio.to_thread(look, entry, roots)
            if not isinstance(found, str):
                return found
            whys.add(found)
        why = next((each for each in ("changed", "broken", "gone") if each in whys), None)
        return {"kind": "closed", "why": why} if why else None

    async def commission_artifact_folder(self, commission_id: str, artifact_id: str) -> Path | None:
        """Return the directory something a commission handed over lies in, or None where it is not there any more.

        Of several places, the one that what is shown of it comes from; of a
        file that was changed everywhere, the last one.
        """
        from nekopower.host import handed_files

        changed: Path | None = None
        async for entry, roots in self._artifact_candidates(commission_id, artifact_id):
            folder, stands = await asyncio.to_thread(handed_files.folder_of, entry, roots)
            if stands:
                return folder
            changed = changed or folder
        return changed

    async def mcp_tools(self) -> dict[str, Any]:
        """Return the MCP tools there are by server, with how each server is set, for a page that shows them.

        ``{"adapter", "plugins_on", "category", "servers", "unreadable"}``.
        ``adapter`` is how the plugin that holds the connections stands
        (``mcp_adapter``): ``"running"``, ``"stopped"`` (installed, not
        running), or ``"missing"`` (not installed, or the plugin server
        did not answer). ``plugins_on`` whether the plugins are switched on
        (off, no tool is listed). ``category`` is ``{"mode", "auto"}`` of
        the setting all servers share. Each server is ``{"server", "mode",
        "effective", "tools"}``: ``mode`` what was set for it (``"auto"``:
        nothing of its own, it goes by the shared setting), ``effective``
        what that comes to, ``tools`` its tools as ``{"id", "name",
        "description"}``. A server that has a setting and no tool now is
        listed too, so that the setting can be seen and changed.
        ``unreadable`` says the permission file cannot be read: every mode
        reads as forbidden then, and none can be set.
        """
        from nekopower.host.capabilities import KIND_MCP_TOOL, MCP_ADAPTER_PLUGIN_ID
        from nekopower.host.permissions import AUTO_POLICY, MCP_SERVER_CATEGORY

        # A plugin server that does not answer lists nothing: the adapter reads as missing then.
        found = next((item for item in await self.catalog.installed() if item.get("id") == MCP_ADAPTER_PLUGIN_ID), None)
        adapter = "missing" if found is None else "running" if found.get("status") == "running" else "stopped"
        tools: dict[str, list[dict[str, Any]]] = {}
        for item in await self.registry.list():
            if item.kind != KIND_MCP_TOOL:
                continue
            # An MCP tool is guarded by its server's setting: the key is the server's name.
            server = str(item.permission_key).strip()
            name = item.id.split(":", 2)[-1] if item.id.count(":") >= 2 else item.title
            tools.setdefault(server, []).append({"id": item.id, "name": name, "description": item.description})
        snapshot = await self.permission_store.snapshot()
        configured = {str(name): mode for name, mode in snapshot["mcp_servers"].items() if name != "*"}
        servers = []
        for server in sorted({*tools, *configured}, key=str.casefold):
            servers.append(
                {
                    "server": server,
                    "mode": configured.get(server, "auto"),
                    "effective": await self.permission_store.mode(MCP_SERVER_CATEGORY, server),
                    "tools": tools.get(server, []),
                }
            )
        return {
            "adapter": adapter,
            "plugins_on": self.registry.plugins_enabled(),
            "category": {
                "mode": snapshot["categories"].get(MCP_SERVER_CATEGORY, "auto"),
                "auto": AUTO_POLICY[MCP_SERVER_CATEGORY],
            },
            "servers": servers,
            "unreadable": bool(snapshot.get("unreadable")),
        }

    async def usage_limit(self) -> dict[str, Any]:
        """Return how much the work on one commission may use before the user is asked, as a page shows it.

        ``{"tokens", "set", "default", "min", "max"}``: ``tokens`` what
        holds now (None for no limit), ``set`` what the user set (None
        while the default holds), ``default`` the setting of the build,
        ``min`` and ``max`` what it can be set within.
        """
        from config.nekopower_settings import TASK_AGENT_USAGE_LIMIT_TOKENS
        from nekopower.host.usage_limit import bounds

        chosen = await self.usage_limit_store.get()
        default = int(TASK_AGENT_USAGE_LIMIT_TOKENS or 0)
        least, most = bounds()
        return {
            "tokens": chosen if chosen is not None else (default or None),
            "set": chosen,
            "default": default or None,
            "min": least,
            "max": most,
        }

    async def set_usage_limit(self, tokens: int | None) -> dict[str, Any]:
        """Set how much one commission may use before the user is asked; None goes back to the default.

        Returns ``usage_limit``. Holds from the next model request on, for
        commissions under way as well; what the user allowed one of them
        beyond the limit stays. Raises ``ValueError`` (``out_of_range``)
        for what is no whole number within the bounds, and nothing is
        written; ``OSError`` when its file cannot be written, and the
        limit is what it was.
        """
        await self.usage_limit_store.put(tokens)
        return await self.usage_limit()

    async def work_limits(self) -> dict[str, Any]:
        """Return how long one commission may work and how many messages it may be sent in a runtime that reports no tokens.

        ``{"seconds": {"value", "set", "default", "min", "max"}, "messages": ...}``, as ``usage_limit`` says it.
        """
        return work_limit_view(await self.work_limit_store.get())

    async def set_work_limits(self, changes: dict[str, int | None]) -> dict[str, Any]:
        """Set either limit or both, by name; None goes back to the default. Returns ``work_limits``.

        Holds for commissions that begin after it. Raises ``ValueError``
        for a number out of bounds and ``OSError`` as ``set_usage_limit`` does.
        """
        await self.work_limit_store.put(changes)
        return await self.work_limits()

    async def archive_project(self, project: str) -> dict[str, Any]:
        """Put a project away into the archive, as the user asks; returns it as a page shows it.

        What the host does by itself for a project nothing was commissioned
        for in a long while, done now, and without the summary a model
        writes then: no model is called. Nothing is removed: its rules,
        entries and reviews go with it, its sessions stay in the ledger,
        and a commission that names it later brings it back. Raises
        ``LookupError`` for a project that is not there (or is archived
        already), ``ProjectUnreadable`` for one whose record cannot be
        read, ``ProjectBusy`` while something is at work in it or a
        commission was filed under it meanwhile, ``ProjectNotMoved`` when
        its directory could not be moved (a file in it is held open).
        """
        if self._shut_down:
            raise HostShuttingDown("the host is shutting down")
        # Not while its working directory is changed or a task agent is made for it.
        async with self._project_lock:
            # The one commissions of no project are filed under is not a project to put away.
            kept, readable = (None, True) if project == DEFAULT_PROJECT else await self.space.read_project(project)
            if kept is None:
                raise LookupError(project)
            if not readable:
                raise ProjectUnreadable(project)
            busy = await self._project_busy(project)
            if busy is not None:
                # (Why, as for a project that is to work somewhere else: ``set_project_workdir``.)
                raise ProjectBusy(busy)
            # Looked at again where it is moved, under the lock commissions are filed and taken
            # up under: one filed since the look above leaves it where it is, and so does one
            # taken up again since (that one was counted before; it shows in when the project
            # was last in use).
            archived = await self.space.archive_project(
                project, commissions=kept.commissions, unless_touched_since=kept.last_commission_at
            )
            if archived is None:
                again, readable = await self.space.read_project(project)
                if again is None:
                    # Put away meanwhile by the host itself, which does not wait for this lock.
                    raise LookupError(project)
                if not readable:
                    raise ProjectUnreadable(project)
                if again.commissions != kept.commissions or again.last_commission_at > kept.last_commission_at:
                    raise ProjectBusy("at_work")
                # Its directory could not be moved (on Windows, while a file in it is held open).
                raise ProjectNotMoved(project)
            return archived.to_json()

    # -- runtimes ---------------------------------------------------------

    def _runtime_driver(self, name: str) -> runtime_drivers.ManagedRuntimeDriver:
        """Return the driver of an optional runtime; raises ``LookupError`` for the built-in one and an unknown name."""
        driver = self._runtime_drivers.get(name)
        if driver is None:
            raise LookupError(name)
        return driver

    def _forget_in_runtimes(self, session_dir: Path) -> bool:
        """Remove what the optional runtimes kept of a session. Blocking; returns whether one had something of it."""
        return any([driver.forget_session(session_dir) for driver in self._runtime_drivers.values()])

    async def default_runtime(self) -> str:
        """Return the runtime new work goes to when nothing says otherwise: the built-in one where the one set is none."""
        name = await self.runtime_settings.get()
        return name if name in self.task_agents.runtime_names() else runtime_drivers.RUNTIME_BUILTIN

    async def runtimes(self) -> dict[str, Any]:
        """Return every runtime a task agent may run in, the built-in one first, and the one new work goes to.

        ``{"default", "runtimes"}``, with one ``{"name", "installed",
        "default", "capabilities", "last_error", "sessions"}`` each: what it
        can do (``RuntimeCapabilities.to_json``), why it could not be used
        the last time it was to be, and how many sessions are in it now.
        Then ``version``, ``min_version`` and ``problem`` (what is the matter
        with its program, by a code; None where it can be used), and
        ``accounts``, what there is of those registered for it (None for a
        runtime that is given none). No agent is started to say so; a
        program that was not looked for in a while is asked its version.
        """
        default = await self.default_runtime()
        names = self.task_agents.runtime_names()
        return {"default": default, "runtimes": await asyncio.gather(*(self._runtime_view(name, default) for name in names))}

    async def _runtime_view(self, name: str, default: str) -> dict[str, Any]:
        driver = self._runtime_drivers.get(name)
        display = getattr(driver, "display", None)
        installed = driver is None or await asyncio.to_thread(driver.installed)
        fitness = getattr(driver, "fitness", None)
        if fitness is not None:
            fit = await asyncio.to_thread(fitness)
        else:
            missing = {"code": "runtime_not_installed", "program": name, "have": None, "need": None}
            fit = {"version": None, "min_version": None, "problem": None if installed else missing}
        return {
            "name": name,
            # What a page calls a runtime of another maker; one that has none goes by its name.
            **({"display": display} if isinstance(display, str) and display else {}),
            "installed": installed,
            **fit,
            "accounts": await self.accounts.summary(name),
            "default": name == default,
            "capabilities": self.task_agents.runtime_capabilities(name).to_json(),
            "last_error": self.task_agents.last_error_of(name),
            "sessions": len(self.task_agents.sessions_in(name)),
        }

    async def runtime_status(self, name: str) -> dict[str, Any]:
        """Return an optional runtime as ``runtimes`` lists it, with what its installation says of itself (``installation``)."""
        driver = self._runtime_driver(name)
        installation = await driver.status()
        accounts = runtime_drivers.accounts_of(driver)
        if accounts is not None:
            # How the user signs in to the program they installed, in a terminal of their own.
            installation = {**installation, "sign_in": await accounts.own_sign_in(name)}
        return {**(await self._runtime_view(name, await self.default_runtime())), "installation": installation}

    async def install_runtime(self, name: str, on_progress: Any = None, *, desktop: bool = False) -> dict[str, Any]:
        await self._runtime_driver(name).install(partial(self.task_agents.stop_runtime, name), on_progress, desktop=desktop)
        return await self.runtime_status(name)

    async def uninstall_runtime(self, name: str, *, purge: bool = False) -> dict[str, Any]:
        async def stop(then: Any = None, *, clear: Any = None) -> bool:
            async def alone() -> None:
                # Those the host has up to look at the sessions the user has in it are ended as well.
                async with self.outside.none_up(name):
                    await then()

            return await self.task_agents.stop_runtime(name, alone if then is not None else None, clear=clear)

        await self._runtime_driver(name).uninstall(stop, purge=purge)
        return await self.runtime_status(name)

    async def runtime_install_state(self, name: str) -> dict[str, Any] | None:
        """Return how far the installing of an optional runtime is, for a page that looks again and again; None for one that does not say.

        Nothing is started for it. dsh says so in ``dsh_status``.
        """
        state = getattr(self._runtime_driver(name), "install_state", None)
        return await asyncio.to_thread(state) if state is not None else None

    def runtime_refused(self, name: str, error: Exception) -> bool:
        """Whether an error of an installing or a removing is that runtime's own word on why it was not done."""
        return self._runtime_driver(name).is_unavailable(error)

    async def set_default_runtime(self, name: str) -> dict[str, Any]:
        """Set the runtime new work goes to; returns ``runtimes``. Raises ``ValueError`` for one there is none of.

        One that is not installed may be set: new work goes to the built-in
        one until it is.
        """
        if name not in self.task_agents.runtime_names():
            raise ValueError(name)
        await self.runtime_settings.put(name)
        return await self.runtimes()

    # The same for dsh by its name, as its page in the console reads it. ``preference`` is the
    # runtime new work goes to.

    async def dsh_status(self) -> dict[str, Any]:
        view = await self.runtime_status(runtime_drivers.RUNTIME_DSH)
        return {
            **view["installation"],
            "sessions": view["sessions"],
            "fallback_reason": view["last_error"],
            "preference": await self.default_runtime(),
            "in_use": view["installed"] and view["default"],
        }

    async def install_dsh(self, on_progress: Any = None) -> dict[str, Any]:
        await self.install_runtime(runtime_drivers.RUNTIME_DSH, on_progress)
        return await self.dsh_status()

    async def uninstall_dsh(self, *, purge: bool = False) -> dict[str, Any]:
        await self.uninstall_runtime(runtime_drivers.RUNTIME_DSH, purge=purge)
        return await self.dsh_status()

    async def set_dsh_preference(self, preference: str) -> dict[str, Any]:
        # What an earlier build called ``auto`` ("dsh wherever it is installed") is the built-in runtime.
        await self.set_default_runtime(runtime_drivers.RUNTIME_BUILTIN if preference == AUTO else preference)
        return await self.dsh_status()

    async def dsh_plugins(self) -> dict[str, Any]:
        return await self._dsh_driver.plugins(self.task_agents.dsh_runtime)

    async def _end_dsh_for_its_plugins(self, now: bool) -> bool:
        return await self._dsh_driver.restart_for_plugins(
            now, self.task_agents.stop_dsh, self.task_agents.interrupt_runs_in,
        )

    # -- settings a page shows --------------------------------------------
    #
    # For the page about the runtime (``app/agent_server/api_console.py``).

    async def model_window(self) -> dict[str, Any] | None:
        """Return what sessions of the task agent model are managed for; None while no model is configured.

        ``ModelCapabilityStore.describe_window`` of the model as it is
        configured now, with ``model``: its name.
        """
        config = await self._task_agent_model()
        if not config or not config.get("model"):
            return None
        described = await self.model_capabilities.describe_window(config.get("base_url"), config.get("model"))
        return {
            "model": str(config.get("model")),
            "id": _model_identity(config.get("base_url"), config.get("model")),
            **described,
        }

    async def set_model_window(self, **changes: Any) -> dict[str, Any]:
        """Change what sessions of the task agent model are managed for; returns ``model_window``.

        ``context_window`` and ``compact_at`` in tokens, ``idle_compact_after``
        in seconds; None for one of them goes back to the setting, and one
        that is not given stays as it is. ``idle_compact_on`` (a bool)
        switches summing up idle sessions on or off. Raises ``LookupError``
        while no model is configured, ``ValueError`` for a value the store
        refuses (nothing is changed then) and ``TypeError`` for a name that
        is none of the four. With ``expected_model`` (the ``id`` of the
        model the page read the settings of, from ``model_window``),
        raises ``ModelChanged`` when the model configured now is another,
        or one of the same name at another address: nothing is written.
        """
        expected_model = changes.pop("expected_model", None)
        unknown = sorted(set(changes) - {"context_window", "compact_at", "idle_compact_after", "idle_compact_on"})
        if unknown:
            raise TypeError(f"unknown window setting: {', '.join(unknown)}")
        config = await self._task_agent_model()
        if not config or not config.get("model"):
            raise LookupError("no task agent model is configured")
        base_url, model = config.get("base_url"), config.get("model")
        if expected_model is not None and _model_identity(base_url, model) != expected_model:
            # The page shows the settings of one model; they are not written to another,
            # nor to one of the same name at another address.
            raise ModelChanged(str(model))
        store = self.model_capabilities
        async with self._model_window_lock:
            return await self._write_model_window(store, base_url, model, changes)

    async def _write_model_window(self, store: Any, base_url: Any, model: Any, changes: dict[str, Any]) -> dict[str, Any]:
        """Write what ``set_model_window`` was given; all of it, or none of it."""
        before = await store.describe_window(base_url, model)
        # The window last: setting it forgets what the user was told about the model, which
        # going back cannot bring back. By then the others were taken, and a window that
        # will not do is refused before anything of it is written.
        setters = (
            ("compact_at", store.set_compact_at, "compact_at_set"),
            ("idle_compact_after", store.set_idle_compact_after, "idle_compact_after_set"),
            ("idle_compact_on", store.set_idle_compact_on, "idle_compact_on"),
            ("context_window", store.set_context_window, "set"),
        )
        done: list[tuple[Any, Any]] = []
        try:
            for name, setter, was in setters:
                if name in changes:
                    await setter(base_url, model, changes[name])
                    done.append((setter, before.get(was)))
        except ValueError:
            # One page saves them together: none of them is to stay changed.
            for setter, value in reversed(done):
                await setter(base_url, model, value)
            raise
        window = await self.model_window()
        assert window is not None
        return window

    async def _project_busy(self, project: str) -> str | None:
        """Return why a project's working directory cannot be changed now, or None when it can.

        ``"at_work"`` while a session of the project is open in a runtime
        with a run under way, waiting for the user or being summed up, or
        has a commission that is queued, at work or waiting: what is under
        way goes on where it began. ``"tree_not_landed"`` while a git
        worktree of it holds work that waits for the user to decide on:
        it is landed where it was made from. Whoever adds another way for a project
        to be in the middle of something (a session writing in a copy of
        the directory, a copy not brought back yet) adds it here.
        """
        # Of every character: the directory is the project's, not one character's.
        rows = await self.ledger.find_sessions(project=project, limit=500, commissions_each=0)
        if any(row.session.status in _SESSION_AT_WORK for row in rows):
            return "at_work"
        # Every commission under way, not the last few of each session: one that waits may be old.
        sessions = {row.session.id for row in rows}
        under_way = await self.ledger.select(statuses=("queued", "working", "waiting_user"))
        if any(commission.project == project or commission.session_id in sessions for commission in under_way):
            return "at_work"
        if await self.ledger.trees_pending(project):
            # A git worktree of it holds work that was not landed in its directory:
            # landed, discarded or left to the user first (``worktrees``).
            return "tree_not_landed"
        return None

    async def working_directory(self, workdir: Any) -> Path:
        """Return a directory task agents may be given to work in; see ``_working_directory``."""
        return await self._working_directory(workdir)

    async def _working_directory(self, workdir: Any) -> Path:
        """Return a directory the user named for task agents to work in; ``ValueError`` with a code for one that will not do.

        ``not_absolute`` for what is not a whole path, ``not_a_directory``
        for one that is not there, ``host_directory`` for where the host
        keeps its own things (the ledger, the permissions, the task agent
        space), anything inside that, and anything that holds it.
        """
        from nekopower.runtime.permissions import is_inside

        if not isinstance(workdir, str) or not workdir.strip() or "\0" in workdir or not os.path.isabs(workdir):
            raise ValueError("not_absolute")
        wanted = Path(workdir)

        def looked_at() -> tuple[bool, Path, Path]:
            return wanted.is_dir(), Path(os.path.realpath(wanted)), Path(os.path.realpath(self.paths.root()))

        try:
            is_directory, actual, own = await asyncio.to_thread(looked_at)
        except (OSError, ValueError):
            # A name the system will not look at is no directory.
            raise ValueError("not_a_directory") from None
        if not is_directory:
            raise ValueError("not_a_directory")
        if is_inside(actual, own) or is_inside(own, actual):
            raise ValueError("host_directory")
        return wanted

    async def open_session(
        self,
        lanlan_name: str,
        name: str,
        *,
        preset: str = WORKING_PRESET,
        title: str = "",
        duty: str = "",
        description: str = "",
        workdir: str | None = None,
        rules: str = "",
        runtime: str = "",
        account: str = "",
        account_unasked: bool = False,
        partners: Any = None,
    ) -> dict[str, Any]:
        """Make a task agent for something lasting, as the user asks: a new project and its first session.

        ``name`` is the project's and the session's; ``preset`` what kind
        of task agent it is (one of ``templates()`` that is valid): a
        member that does the project's work itself unless one is named
        (``orchestrator.WORKING_PRESET``), and the project's leader, which
        only hands work out, with the leader's preset;
        ``title`` and ``duty`` go on its card and ``description`` on the
        project, as the user's own words where the user wrote some, which
        nothing writes over (a line left empty is nobody's, and the first
        review fills it in);
        ``workdir`` is where it works (as for ``set_project_workdir``),
        the directory the host gives it when none is named; ``rules`` are
        written as the project's rules when there are some; ``runtime`` is
        the runtime it runs in from its first commission on, and nowhere
        else, over what its preset names; named none, it goes where new
        work goes. ``account`` is the one of that runtime's it works with
        from then on; named none, the one used last there when it begins.
        ``partners`` are those it may ask in (``set_partners``).
        Nothing is started: it has no commission until one is
        filed under the project.

        Returns ``{"project": ..., "session_id": ...}``. Raises
        ``ValueError`` with a code: ``no_character``, ``bad_name`` (no name
        of a directory, or the name commissions without a project are filed
        under), ``name_taken`` (a project of the name is there, archived
        ones included), ``bad_preset``, one of the directory's, or why that
        runtime cannot take it (``runtimes.RUNTIME_REFUSALS``); and
        ``AccountRefused`` (``no_account``) for an account it does not have.
        """
        from nekopower.host.paths import safe_segment
        from nekopower.host.space import normalize_name

        if not isinstance(lanlan_name, str) or not lanlan_name.strip():
            raise ValueError("no_character")
        # A name that begins with ``_`` is the host's own (``DEFAULT_PROJECT`` is one).
        if not isinstance(name, str) or not name.strip() or name.strip().startswith("_"):
            raise ValueError("bad_name")
        name = name.strip()
        try:
            safe_segment(name, "project")
        except ValueError:
            raise ValueError("bad_name") from None
        if preset == PRESET_OF_KIND["dialogue"] or not any(
            item["valid"] and item["name"] == preset for item in await self.templates(None)
        ):
            raise ValueError("bad_preset")
        refused = await self.task_agents.runtime_refusal(runtime, preset=preset) if runtime else None
        if refused is not None:
            raise ValueError(refused)
        if account:
            await self.accounts.check_named(runtime, account)
        registered = await self._partners_given(partners, runtime)
        wanted = await self._working_directory(workdir) if workdir else None
        # One at a time: of two asked for at once under one name, the second finds the name taken.
        # The same lock as changing where a project works: the record of the project and its
        # session are written here one after the other, and no change comes between the two.
        async with self._project_lock:
            # Among the archived ones as well: commissions are filed by the name, and two of a name would be one.
            # Compared as the space compares names when it files a commission (``normalize_name``).
            if any(normalize_name(project.name) == normalize_name(name) for project in await self.space.list_projects()):
                raise ValueError("name_taken")
            project = await self.space.touch_project(name, workdir=str(wanted) if wanted else None, count=False)
            if description.strip():
                project = await self.space.describe_project(name, description, by="user") or project
            if rules.strip():
                await self.space.write_rules(rules, name)
            card = {
                "workdir": str(wanted) if wanted else None, "preset": preset,
                # The user's where the user wrote something. A line left empty in the form was not
                # emptied by the user: it is nobody's, and the first review fills it in.
                "title": title, "title_by": "user" if title.strip() else None,
                "duty": duty, "duty_by": "user" if duty.strip() else None,
                "wanted_runtime": runtime, "account": account, "partners": registered,
            }
            # (The preset of a project's leader: a task agent the user makes with it is one.)
            if preset == PRESET_OF_KIND["project"]:
                # The project's leader: its commissions come to it, and it hands them out.
                session, _made = await self.task_agents.families.make_leader(lanlan_name.strip(), name, **card)
            else:
                # A member: it does the project's work itself.
                session = await self.ledger.create_session(
                    name=name, lanlan_name=lanlan_name.strip(), project=name, kind="line", **card
                )
        if account and not account_unasked:
            await self.accounts.note_named(runtime, account)
        # The model it is sent to, by its preset, as it is made.
        await self.task_agents.settle_model(session)
        return {"project": project.to_json(), "session_id": session.id}

    async def _partners_given(self, partners: Any, runtime: str) -> str:
        """Return the partners a page gives for a session in a runtime ("" for where new work goes), as its row keeps them."""
        from nekopower.host.partners import given, write

        if not partners:
            return ""
        # (Where no runtime is named, its own kind is not known before it starts: seen to then, ``_partners_in``.)
        always = self._always_asked_in(runtime) if runtime else []
        return write(given(partners, known=self.task_agents.runtime_names(), always=always))

    def _always_asked_in(self, runtime: str) -> list[str]:
        """Return the kinds a session of a runtime starts without any being registered: its own, where it has the host's tools for it."""
        return [runtime] if self.task_agents.runtime_capabilities(runtime).gateway else []

    async def partners_of(self, session_id: str) -> dict[str, Any]:
        """Return the partners of a session as a page shows them; raises ``LookupError`` for no such session.

        ``{"partners": [{"runtime", "display", "note", "available",
        "code"}], "always", "may_have", "why_not", "applies"}``: ``code`` is
        why one cannot be had now (``runtimes.RUNTIME_REFUSALS``),
        ``always`` whom it may ask in without any being registered,
        ``applies`` from when on a change holds.
        """
        from nekopower.host.partners import read
        from nekopower.host.runtimes import RUNTIME_REFUSALS

        kept = await self.ledger.get_session(session_id)
        if kept is None or kept.status == "cleared":
            raise LookupError(session_id)
        always = self._always_asked_in(await self.task_agents.runtime_meant(kept) or await self.default_runtime())
        shown = []
        for partner in read(kept.partners):
            if partner.runtime in always:
                continue
            driver = self._runtime_drivers.get(partner.runtime)
            code = await self.task_agents.partner_refusal(partner.runtime, kept.project)
            assert code is None or code in RUNTIME_REFUSALS
            shown.append({
                "runtime": partner.runtime, "display": getattr(driver, "display", None) or partner.runtime,
                "note": partner.note, "available": code is None, "code": code,
            })
        why_not = None
        if not self.task_agents.may_have_partners(kept):
            why_not = "partners_child"
        elif await self.ledger.shelved(kept):
            why_not = "partners_archived"
        return {
            "partners": shown,
            "always": always,
            "may_have": why_not is None, "why_not": why_not,
            # Every commission opens its session anew, with the tools and the message that go with the partners it has then.
            "applies": "next_commission",
        }

    async def set_partners(self, session_id: str, partners: Any) -> dict[str, Any]:
        """Register whom a session may ask in, all of them at once; holds from its next commission on. Returns ``partners_of``.

        Raises ``LookupError`` for no such session and ``PartnersRefused``
        for what cannot be registered.
        """
        from nekopower.host.partners import given, write

        wanted = given(partners if partners is not None else [], **await self._partners_may_be(session_id))
        await self.ledger.update_session(session_id, partners=write(wanted))
        return await self.partners_of(session_id)

    async def change_partners(self, session_id: str, wanted: Any) -> dict[str, Any]:
        """Change some of whom a session may ask in, and leave the others as they are by then; as ``set_partners`` otherwise.

        A page that is open beside another one knows of no change made there:
        with the whole list it would undo it, and let one be asked in again
        that the user had just taken away.
        """
        from nekopower.host.partners import changed, changes

        read = changes(wanted, **await self._partners_may_be(session_id))
        await self.ledger.rewrite_session(session_id, "partners", lambda kept: changed(kept, read))
        return await self.partners_of(session_id)

    async def _partners_may_be(self, session_id: str) -> dict[str, Any]:
        """Return which runtimes a session's partners may be of (``known``, ``always``); raises as ``set_partners`` does where it may have none."""
        from nekopower.host.partners import PartnersRefused

        now = await self.partners_of(session_id)
        if now["why_not"] is not None:
            raise PartnersRefused(now["why_not"])
        kept = await self.ledger.get_session(session_id)
        own = await self.task_agents.runtime_meant(kept) if kept is not None else ""
        return {"known": self.task_agents.runtime_names(), "always": self._always_asked_in(own) if own else []}

    async def open_member(
        self, lanlan_name: str, project: str, *, preset: str = WORKING_PRESET, title: str = "", duty: str = "",
        runtime: str = "", account: str = "",
    ) -> dict[str, Any]:
        """Add a task agent to a project that is there, as the user asks: a member that does work of the project.

        ``preset`` is what kind it is (one of ``templates()`` that is
        valid, and not the leader's: a project gets its leader with
        ``derive_leader``); ``title`` and ``duty`` go on its card, as the
        user's words where the user wrote some. It works where the
        project does. One that can change files, added beside a member
        that works in the project's directory, has a git worktree made
        for each of its commissions where one can be made, so that the
        two do not wait for each other (``seat``): told by the host
        here, and not for whoever calls this to work out. ``runtime`` and
        ``account`` are as for ``open_session``. Nothing is
        started: it takes commissions that name it, or that its leader
        hands it.

        Returns ``{"session_id", "seat"}``. Raises ``ValueError`` with a
        code (``no_character``, ``bad_preset``, ``too_many_members``
        for a project that has as many members that take work as it may,
        ``PROJECT_MEMBERS_MAX``, or why that runtime cannot take it;
        ``AccountRefused`` as for ``open_session``) and ``LookupError``
        for a project that is not there (or is archived).
        """
        if not isinstance(lanlan_name, str) or not lanlan_name.strip():
            raise ValueError("no_character")
        if preset in (PRESET_OF_KIND["project"], PRESET_OF_KIND["dialogue"]) or not any(
            item["valid"] and item["name"] == preset for item in await self.templates(project)
        ):
            raise ValueError("bad_preset")
        refused = await self.task_agents.runtime_refusal(runtime, preset=preset, project=project) if runtime else None
        if refused is not None:
            raise ValueError(refused)
        if account:
            await self.accounts.check_named(runtime, account)
        from nekopower.host.templates import model_name

        async with self._project_lock:
            known = {item.name: item for item in await self.space.list_projects(include_archived=False)}
            if project not in known or project == DEFAULT_PROJECT:
                raise LookupError(project)
            from config.nekopower_settings import PROJECT_MEMBERS_MAX

            taking = [
                member
                for member in await self.ledger.members(lanlan_name.strip(), project)
                if await self.ledger.session_alive(member)
            ]
            if len(taking) >= PROJECT_MEMBERS_MAX:
                # As many as its leader is told of, and may open itself (``TaskAgentManager._hand_over``).
                raise ValueError("too_many_members")
            resolved = await asyncio.to_thread(self.task_agents.templates.resolve, preset, project)
            seat = await self.task_agents.seat_of_new_member(project) if resolved.changes_files else ""
            session = await self.ledger.create_session(
                name=await self.ledger.member_name(
                    lanlan_name.strip(), project, f"{project}/{model_name(preset)}"
                ),
                lanlan_name=lanlan_name.strip(),
                project=project,
                kind="line",
                workdir=known[project].workdir,
                preset=preset,
                seat=seat,
                title=title, title_by="user" if title.strip() else None,
                duty=duty, duty_by="user" if duty.strip() else None,
                wanted_runtime=runtime, account=account,
            )
        if account:
            await self.accounts.note_named(runtime, account)
        await self.task_agents.settle_model(session)
        return {"session_id": session.id, "seat": session.seat}

    async def change_duty(self, session_id: str, preset: str) -> dict[str, Any]:
        """Change what kind of task agent a session is, as the user asks: its preset.

        For a member of a project and a session of one commission, to
        any preset of ``templates()`` that is valid but the leader's (a
        project gets its leader with ``derive_leader``). What it may do
        and what it is told of its role are the new preset's from its
        next start; a run under way goes on as it was opened
        (``at_work`` in the answer). To a preset that can change files
        nobody is asked: it is the user who says so. The model it is
        sent to is the new preset's from its next start. See
        ``TaskAgentManager.change_duty`` for what is returned and raised.
        """
        self._first_use()
        # With the lock a project's members are made under: where a member that changes
        # files works is told from the others, and none is added between the look and the write.
        async with self._project_lock:
            return await self.task_agents.change_duty(session_id, preset, by="user")

    async def set_model(self, session_id: str, slot: str | None) -> dict[str, Any]:
        """Set which model one task agent is sent to, as the user asks, or take that away (``slot`` None).

        For a project's leader, a member of a project and a task agent
        of one commission. ``slot`` is one of ``role_models()["slots"]``.
        It is sent there from its next start, whatever preset it has or
        is given later, until the user takes the setting away; then it
        goes by its preset again. See ``TaskAgentManager.set_model`` for
        what is returned and raised.
        """
        self._first_use()
        return await self.task_agents.set_model(session_id, slot)

    async def dismiss(self, session_id: str) -> dict[str, Any]:
        """Dismiss a task agent, as the user asks: it takes no work until the user recalls it.

        For a project's leader, a member of a project and a task agent
        of one commission, by the session it works in. Nothing of it is
        removed: what was said in it, where it worked and what it did
        stay on record, and it is found in ``library()``. Nothing is
        stopped for it either. A project whose leader is dismissed has
        none from then on: its commissions go to its members, and no
        rule of the host gives it another (``Families``); the user
        recalls it, or has one made.

        Returns ``{"session_id", "agent_id", "changed", "dismissed_at"}``;
        ``changed`` is False for one that was dismissed already. Raises
        ``LookupError`` for a session that is not on record, and
        ``ValueError`` with a code: ``not_dismissable`` (a task
        agent another one started, a copy, or a session its task agent
        works in no longer), ``at_work`` (a commission is under way in
        it or in a copy of its session: stopped first, or waited for)
        and ``tree_not_landed`` (a git
        worktree of it holds work that is not landed).
        """
        self._first_use()
        # With the locks a commission is placed under: none is filed in it between the look
        # at what is under way there and the write (``Families.settle``).
        async with self._project_lock, self.task_agents.families.placing:
            if self.task_agents.on_its_way_to(session_id):
                # A commission is being handed over to it: at work as good as, and not on record yet.
                raise ValueError("at_work")
            session, agent, changed = await self.ledger.dismiss_agent(session_id, by="user")
        if session is None or agent is None:
            raise LookupError(session_id)
        return {
            "session_id": session.id, "agent_id": agent.id, "changed": changed, "dismissed_at": agent.dismissed_at,
        }

    async def rename(self, session_id: str, name: str) -> dict[str, Any]:
        """Rename a familiar, updating both its agent record and current session name.

        One that goes on with a session of another program is renamed as that
        is, there too where it can be; raises ``OutsideRefused`` where its
        program does not do it.
        """
        self._first_use()
        if await self.outside.records.get(session_id) is not None:
            clean = " ".join(str(name or "").split())
            if not clean or len(clean) > 64:
                raise ValueError("bad_name")
            before = await self.ledger.get_session(session_id)
            if before is None:
                raise LookupError(session_id)
            # Looked at first: nothing is changed there for a name it cannot have here. (And kept for it until it has
            # it: its program may have to be started for that, and another may be given the same name meanwhile.)
            wanted = (before.lanlan_name, clean)
            if wanted in self._names_wanted:
                raise ValueError("name_taken")
            self._names_wanted.add(wanted)
            try:
                if await self.outside.records.name_taken(session_id, clean):
                    raise ValueError("name_taken")
                await self.outside.rename(session_id, clean)
            finally:
                self._names_wanted.discard(wanted)
            now = await self.ledger.get_session(session_id) or before
            return {"session_id": now.id, "agent_id": now.agent_id, "name": now.name, "changed": now.name != before.name}
        if self._names_wanted:
            mine = await self.ledger.get_session(session_id)
            if mine is not None and (mine.lanlan_name, " ".join(str(name or "").split())) in self._names_wanted:
                raise ValueError("name_taken")
        async with self._project_lock:
            session, agent, changed = await self.ledger.rename_agent(session_id, name, by="user")
        if session is None or agent is None:
            raise LookupError(session_id)
        return {"session_id": session.id, "agent_id": agent.id, "name": session.name, "changed": changed}

    async def get_colony_layout(self) -> dict[str, dict[str, float]]:
        """Return persisted colony map positions."""
        return await self.colony_layout.get()

    async def set_colony_layout(self, positions: dict[str, Any]) -> dict[str, dict[str, float]]:
        """Persist colony map positions."""
        return await self.colony_layout.put(positions)

    async def patch_colony_layout(self, updates: dict[str, Any]) -> dict[str, dict[str, float]]:
        """Atomically merge delta colony map edits (coordinates or None deletions)."""
        return await self.colony_layout.patch(updates)

    async def merge(self, session_id: str, into_session_id: str) -> dict[str, Any]:
        """Merge one member of a project into another, as the user asks: the one that stays takes over all the other was.

        The other is no task agent of its own from then on: it is in
        no library and is not recalled. Every session it worked in and
        every commission worked on there are the one's that stays, so
        what that one has done (``resume``) is what both did; the
        commissions that waited for the other and were never started
        wait for the one that stays. Nothing is removed, and no
        conversation is joined to another.

        Returns ``{"session_id", "merged", "name", "commissions"}``.
        Raises ``LookupError`` for a session that is not on record, and
        ``ValueError`` with a code: ``not_mergeable`` (not two members
        of one project, each by the session it works in), ``ended`` (the
        one that is to stay takes no work), ``at_work`` (a commission of
        the other was started and is under way) and ``tree_not_landed``
        (a git worktree of the other holds work that is not landed).
        """
        self._first_use()
        # With the locks a commission is placed under: none is filed in either between the look and the write.
        async with self._project_lock, self.task_agents.families.placing:
            return await self.task_agents.merge(session_id, into_session_id, by="user")

    async def recall(self, session_id: str, project: str | None = None) -> dict[str, Any]:
        """Recall a shelved task agent, as the user asks: it takes work again, where it was or in another project.

        By the session it works in. Without ``project`` (or with the
        one it is a member of) it is back where it was: in the session
        it has while that was in use not long ago
        (``SESSION_SINGLE_LIFETIME_DAYS``), which is then gone on with
        as it stands; in a new session of the same place otherwise,
        which begins with nothing said and is told who it is with its
        first commission (``TaskAgentManager``). With another
        ``project`` it becomes a member of that one, in a new session:
        it works where the project does, and gets its place among the
        members as a new one of its preset would (``open_member``). Its
        name, its card and its preset go with it; the model it is sent
        to is settled anew. The session it had stays on record, read
        only. A leader the user dismissed is recalled to lead its
        project again, and nowhere else: by the same rule in the
        session it has or in a new one, and not while the project has
        another leader by now.

        Returns ``{"session_id", "agent_id", "was", "project",
        "changed", "anew"}``: the session it works in from here on,
        the one it had, and whether that is a new one. ``changed`` is
        False for one that takes work as it stands. Raises
        ``LookupError`` for a session, or a project, that is not on
        record (the project's name is the error's then) and
        ``ValueError`` with a code: ``not_recallable`` (its kind, a
        session its task agent works in no longer, or a leader that is
        to go to another project), ``leader_there`` (the project it
        led has another leader by now), ``project_archived``
        (the project it was a member of is, and none is named),
        ``too_many_members`` (``PROJECT_MEMBERS_MAX``), ``bad_preset``
        (the other project has no preset of its name that can be used)
        ``tree_not_landed`` (it is to have a new session while a git
        worktree of the one it has holds work that is not landed) and
        ``at_work`` (it is to have a new session while a commission is
        under way in a copy of the one it has).
        """
        from config.nekopower_settings import PROJECT_MEMBERS_MAX, SESSION_SINGLE_LIFETIME_DAYS
        from nekopower.host.ledger import AGENT_KINDS

        self._first_use()
        if project is not None and (not isinstance(project, str) or not project.strip() or project == DEFAULT_PROJECT):
            raise LookupError(str(project))
        async with self._project_lock, self.task_agents.families.placing:
            kept = await self.ledger.get_session(session_id)
            if kept is None:
                raise LookupError(session_id)
            agent = await self.ledger.agent_of(kept.id)
            if kept.kind not in AGENT_KINDS or agent is None or agent.session_id != kept.id:
                raise ValueError("not_recallable")
            leads = kept.kind == "project"
            is_dialogue = kept.kind == "dialogue"
            is_outside = kept.kind == "outside"
            if (leads and project is not None and project != kept.project) or (
                (is_dialogue or is_outside) and project is not None
            ):
                # A leader leads its own project, a dialogue agent stays on its own channel, and one of
                # another program is where the user works on it there.
                raise ValueError("not_recallable")
            if not await self.ledger.shelved(kept):
                # It takes work as it stands: nothing to recall, wherever it was to go.
                return {
                    "session_id": kept.id, "agent_id": agent.id, "was": kept.id, "project": kept.project,
                    "changed": False, "anew": False,
                }
            here = kept.project if kept.kind in PROJECT_KINDS else None
            moving = project is not None and project != here
            member_of = project if moving else here
            workdir, seat = kept.workdir, kept.seat
            # The leader that made it, where it stays that leader's member.
            made_by = None if moving else kept.parent_id
            if member_of is not None:
                known = {item.name: item for item in await self.space.list_projects(include_archived=False)}
                if member_of not in known:
                    if moving:
                        raise LookupError(member_of)
                    raise ValueError("project_archived")
            if member_of is not None and not leads:
                taking = [
                    member
                    for member in await self.ledger.members(kept.lanlan_name, member_of)
                    if member.id != kept.id and await self.ledger.session_alive(member)
                ]
                if len(taking) >= PROJECT_MEMBERS_MAX:
                    raise ValueError("too_many_members")
                if moving:
                    if kept.preset == PRESET_OF_KIND["project"]:
                        # (A member a ledger of long ago left with the leader's preset: no member
                        # is added to a project as that, ``open_member``.)
                        raise ValueError("bad_preset")
                    try:
                        resolved = await asyncio.to_thread(self.task_agents.templates.resolve, kept.preset, member_of)
                    except Exception:  # noqa: BLE001 - the project has no preset of that name that can be used
                        raise ValueError("bad_preset") from None
                    workdir = known[member_of].workdir
                    seat = await self.task_agents.seat_of_new_member(member_of) if resolved.changes_files else ""
                elif kept.seat == "":
                    # Where it was, in the project's directory: that may be another member's by
                    # now, one added while this one took no work (``seat_of_new_member`` counts
                    # those that do), and the two would wait for each other there. Chosen anew,
                    # as for a member whose kind is changed (``change_duty``).
                    try:
                        writes = bool(
                            (await asyncio.to_thread(self.task_agents.templates.resolve, kept.preset, member_of)).changes_files
                        )
                    except Exception:  # noqa: BLE001 - one whose preset cannot be read counts as one that changes files
                        writes = True
                    if writes:
                        seat = await self.task_agents.seat_of_new_member(member_of, but=kept.id)
            # In use not long ago, it goes on in the session it has (dismissed, and recalled
            # before it would have been shelved anyway): what was said there is at hand. Longer
            # ago, a new one: nothing of that is cached with the model's provider any more, and
            # reading it all again costs more than it is worth by then.
            lifetime = SESSION_SINGLE_LIFETIME_DAYS * 86400.0
            # (One of another program is that one session, and what was said in it is with that program.)
            anew = not is_outside and (moving or self.ledger._clock() - kept.last_active_at >= lifetime)
            if anew and not moving and kept.workdir:
                # Where its files are by now. The data folder may have been moved by hand since
                # the session it had was kept, and that one is found again by the place its
                # session is on record at (``_workdir_of``); a new session has no such place, and
                # would be opened where the files used to be. (A directory elsewhere, a project
                # of the user's, is where it was, and is written as it was.)
                tasks = self.task_agents
                try:
                    found = await asyncio.to_thread(lambda: tasks._workdir_of(kept, tasks._session_dir_of(kept)))
                except Exception:  # noqa: BLE001 - recalled all the same, where the record has it working
                    logger.warning("where session %s works by now could not be looked up", kept.id, exc_info=True)
                    found = kept.workdir
                if Path(found) != Path(kept.workdir):
                    workdir = str(found)
            into = (
                {"kind": kept.kind if (leads or is_dialogue) else "line" if member_of is not None else "single",
                 "project": member_of if member_of is not None else kept.project,
                 "workdir": workdir, "seat": seat, "parent_id": made_by}
                if anew
                else None
            )
            session, agent, changed = await self.ledger.recall_agent(
                kept.id, by="user", into=into, seat=seat if into is None and seat != kept.seat else None
            )
        if session is None or agent is None:
            raise LookupError(session_id)
        made = session.id != kept.id
        if made:
            # The model it is sent to, by its preset, as a session that is made.
            await self.task_agents.settle_model(session)
        return {
            "session_id": session.id, "agent_id": agent.id, "was": kept.id, "project": session.project,
            "changed": changed, "anew": made,
        }

    async def library(
        self,
        project: str | None = None,
        lanlan_name: str | None = None,
        *,
        loose: bool = False,
        limit: int | None = None,
        offset: int = 0,
        outside: bool = True,
    ) -> dict[str, Any]:
        """Return the shelved task agents: those that take no work until the user recalls them (``recall``).

        ``{"familiars": [...], "total": int}``, the one shelved last
        first. The members of ``project`` when one is named, those of
        one commission that belong to no project with ``loose``, all of
        both otherwise; of one character when named. Each:
        ``session_id`` (what it is dismissed and recalled by),
        ``agent_id``, ``name``, ``kind``, ``project``, ``lanlan_name``,
        ``preset``, ``avatar``, ``label``, ``title``, ``duty``,
        ``summary``, ``shelved`` (``dismissed`` by the user, or ``idle``
        for one whose last commission was over long ago), ``since``
        (when it was shelved),
        ``done`` (how many commissions it has done) and
        ``last_active_at``. ``limit`` of them from ``offset`` on
        (``LIBRARY_PAGE_ROWS`` when not said, ``LIBRARY_PAGE_MAX_ROWS``
        at most); ``total`` counts all of them. Without ``outside``,
        neither has those the user went on with from another program.
        Read from the ledger and the template files: no model is asked.
        """
        from config.nekopower_settings import LIBRARY_PAGE_MAX_ROWS, LIBRARY_PAGE_ROWS
        from nekopower.host.templates import SHADOW

        self._first_use()
        page = LIBRARY_PAGE_ROWS if limit is None else max(1, min(int(limit), LIBRARY_PAGE_MAX_ROWS))
        rows, total = await self.ledger.library(
            lanlan_name=lanlan_name, project=project, loose=loose, limit=page, offset=max(int(offset), 0), outside=outside,
        )
        wanted = {row.session.project if row.session.project != DEFAULT_PROJECT else None for row in rows}

        def listings() -> dict[str | None, dict[str, Any]]:
            return {name: {item.name: item for item in self.task_agents.templates.listing(name)} for name in wanted}

        try:
            templates = await asyncio.to_thread(listings)
        except Exception:  # noqa: BLE001 - they are listed without what their templates say
            logger.warning("reading the templates for the library failed", exc_info=True)
            templates = {}
        familiars: list[dict[str, Any]] = []
        for row in rows:
            session = row.session
            scope = session.project if session.project != DEFAULT_PROJECT else None
            listed = templates.get(scope, {}).get(session.preset)
            found = listed.template if listed is not None else None
            familiars.append(
                {
                    "session_id": session.id,
                    "agent_id": row.agent.id,
                    "name": row.agent.name,
                    "kind": session.kind,
                    # (A member's and a dismissed leader's; None for one of a commission that belongs to none.)
                    "project": session.project if session.kind in PROJECT_KINDS else None,
                    "lanlan_name": session.lanlan_name,
                    "preset": session.preset,
                    "avatar": SHADOW if session.preset == SHADOW else (found.avatar if found is not None else "general"),
                    "label": found.label if found is not None else "",
                    "title": session.title,
                    "duty": session.duty,
                    "summary": session.summary,
                    "shelved": row.shelved,
                    "since": row.since,
                    "done": row.done,
                    "level": growth.standing(row.counted),
                    "last_active_at": session.last_active_at,
                }
            )
        return {"familiars": familiars, "total": total}

    async def familiar_of(self, commission_id: str) -> dict[str, Any] | None:
        """Return who works on a commission and what level it has (``Ledger.familiar_of``); None where no task agent does."""
        return await self.ledger.familiar_of(commission_id)

    async def resume(
        self, session_id: str, *, limit: int | None = None, before: int | None = None
    ) -> dict[str, Any] | None:
        """Return what a task agent has done so far, from what is on record of it; None for a session that is none's.

        By any session of it. Put together from the ledger
        (``Ledger.resume``): no model is asked and nothing is written.

        ``{"agent", "sessions", "counts", "usage", "projects", "jobs",
        "next", "more", "events"}``. ``agent``: ``id``, ``name``,
        ``lanlan_name``, ``created_at``, ``dismissed_at``,
        ``recalled_at``, ``session_id`` (the one it works in), and of
        that one ``kind``, ``project``, ``preset``, ``title``, ``duty``,
        ``summary`` and ``shelved`` ("" while it takes work).
        ``sessions``: every session it worked in, the newest first
        (``id``, ``name``, ``kind``, ``project``, ``created_at``,
        ``last_active_at``, ``current``). ``counts``: how many
        commissions it was given (``all``) and how they stand
        (``done``, ``failed``, ``cancelled``, ``blocked``,
        ``under_way``). ``usage``: what its sessions used
        (``requests``, ``input``, ``output``, ``cache_read``,
        ``cache_write``, ``tokens``). ``projects``: those its
        commissions were of, the one last worked for first
        (``project``, None for those that belong to none;
        ``first_at``, ``last_at``, ``done``, ``commissions``,
        ``archived``). ``jobs``: the commissions, the newest first
        (``id``, ``title``, ``project``, ``status``, ``created_at``,
        ``started_at``, ``ended_at``, ``result``: the beginning of how
        it ended, ``session_id``), ``limit`` of them
        (``RESUME_PAGE_ROWS`` when not said) before ``before``, which
        is the ``next`` of the page before; ``more`` says whether older
        ones are left. ``events``: what is on record of the task agent
        itself, the newest first (``at``, ``kind``: ``duty_changed``,
        ``dismissed`` or ``recalled``; ``session_id``, ``detail``).
        """
        from config.nekopower_settings import RESUME_PAGE_MAX_ROWS, RESUME_PAGE_ROWS, RESUME_RESULT_MAX_TOKENS
        from nekopower.host.ledger import PROJECT_KINDS, UNDER_WAY_STATUSES

        self._first_use()
        page = RESUME_PAGE_ROWS if limit is None else max(1, min(int(limit), RESUME_PAGE_MAX_ROWS))
        found = await self.ledger.resume(session_id, limit=page, before=before)
        if found is None:
            return None
        agent, current = found["agent"], found["session"]
        try:
            active = {item.name for item in await self.space.list_projects(include_archived=False)}
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - shown without which of them are archived
            logger.warning("listing the projects for a task agent's record failed", exc_info=True)
            active = None
        counts = found["counts"]
        used = found["usage"]
        jobs = [
            {
                "id": item.id,
                "title": item.title,
                "project": item.project if item.project != DEFAULT_PROJECT else None,
                "status": "resting" if item.resting else item.status,
                "created_at": item.created_at,
                "started_at": item.started_at,
                "ended_at": item.ended_at,
                "result": item.result_summary or item.status_reason or "",
                "session_id": item.session_id,
            }
            for item in found["jobs"]
        ]

        def shorten() -> None:
            from utils.tokenize import truncate_to_tokens

            for job in jobs:
                job["result"] = truncate_to_tokens(" ".join(str(job["result"]).split()), RESUME_RESULT_MAX_TOKENS)

        # Off the loop, as what the timeline shortens: counting tokens of a hundred results takes a while.
        await asyncio.to_thread(shorten)
        projects: dict[str | None, dict[str, Any]] = {}
        for item in found["projects"]:
            # Those filed under no project, and under the name commissions without one are filed under, are one.
            name = item["project"] if item["project"] != DEFAULT_PROJECT else None
            kept = projects.get(name)
            if kept is None:
                projects[name] = {
                    **item, "project": name,
                    "archived": bool(name is not None and active is not None and name not in active),
                }
            else:
                kept["first_at"] = min(kept["first_at"], item["first_at"])
                kept["last_at"] = max(kept["last_at"], item["last_at"])
                kept["done"] += item["done"]
                kept["commissions"] += item["commissions"]
        return {
            "agent": {
                "id": agent.id,
                "name": agent.name,
                "lanlan_name": agent.lanlan_name,
                "created_at": agent.created_at,
                "dismissed_at": agent.dismissed_at,
                "recalled_at": agent.recalled_at,
                "session_id": agent.session_id,
                "kind": current.kind if current is not None else None,
                # (A leader's and a member's; None for one of a commission that belongs to none.)
                "project": current.project if current is not None and current.kind in PROJECT_KINDS else None,
                "preset": current.preset if current is not None else "",
                "title": current.title if current is not None else "",
                "duty": current.duty if current is not None else "",
                "summary": current.summary if current is not None else "",
                "shelved": found["shelved"],
            },
            "sessions": [
                {
                    "id": item.id, "name": item.name, "kind": item.kind,
                    "project": item.project if item.project != DEFAULT_PROJECT else None,
                    "created_at": item.created_at, "last_active_at": item.last_active_at,
                    "current": item.id == agent.session_id,
                }
                for item in found["sessions"]
            ],
            "counts": {
                "all": sum(counts.values()),
                "done": counts.get("done", 0),
                "failed": counts.get("failed", 0),
                "cancelled": counts.get("cancelled", 0),
                "blocked": counts.get("blocked", 0),
                "under_way": sum(counts.get(status, 0) for status in UNDER_WAY_STATUSES),
            },
            "usage": {
                "requests": used["requests"],
                "input": used["tokens_in"],
                "output": used["tokens_out"],
                "cache_read": used["tokens_cache_read"],
                "cache_write": used["tokens_cache_write"],
                "tokens": used["tokens_in"] + used["tokens_out"] + used["tokens_cache_read"] + used["tokens_cache_write"],
            },
            "projects": list(projects.values()),
            "jobs": jobs,
            "next": found["next"],
            "more": found["more"],
            "events": found["events"],
            "growth": found["growth"],
        }

    async def worktrees(self, project: str | None = None, lanlan_name: str | None = None) -> list[dict[str, Any]]:
        """Return the git worktrees task agents work in, or left for the user to decide on, the oldest first.

        Of one project, or one character, when named. Each as
        ``ledger.Tree.to_json`` has it (``state`` is one of
        ``ledger.TREE_STATES``, ``reason`` one of
        ``tree_work.TREE_REASONS`` or empty), with ``title`` (its
        commission's) and ``session_name``. Those whose ``state`` is
        ``held``, ``unlanded`` or ``kept`` are the user's to decide on
        (``land_worktree``, ``discard_worktree``, ``keep_worktree``).
        """
        self._first_use()
        return await self.task_agents.trees_view(project=project, lanlan_name=lanlan_name)

    async def land_worktree(self, tree_id: str, *, landing: Any = None, instead_of_pr: bool = False) -> dict[str, Any]:
        """Merge what a git worktree holds into its project's directory (or deliver via ``landing``), as the user asks; see ``TreeWork.land_tree``."""
        self._first_use()
        if instead_of_pr:
            # (Where a target is named as well, that is what holds: ``land_tree`` goes by it.)
            return await self.task_agents.land_tree(tree_id, landing=landing, instead_of_pr=True)
        if landing is None:
            return await self.task_agents.land_tree(tree_id)
        return await self.task_agents.land_tree(tree_id, landing=landing)

    def _pr_repair_wanted(self) -> bool:
        return (
            not self._shut_down
            and (self._enabled_switch is None or self._enabled_switch())
            and (self._task_agents_enabled is None or self._task_agents_enabled())
        )

    def _pr_repair_guard(self) -> PRRepairGuard:
        return PRRepairGuard(self._pr_repair_wanted, self.wakes.stop_guard())

    async def set_worktree_pr_auto_repair(self, tree_id: str, enabled: bool) -> None:
        """Set whether GitHub can wake the familiar for this pull request."""
        self._first_use()
        await self.task_agents.set_pr_auto_repair(tree_id, enabled)

    async def repair_worktree_pr(self, tree_id: str) -> None:
        """Resume the familiar whose delivered PR has failing checks or review feedback."""
        self._first_use()
        guard = self._pr_repair_guard()
        if not guard.wanted():
            raise ValueError("pr_repair_unavailable")
        await self.task_agents.repair_pr(tree_id, guard=guard)

    async def latest_worktree_pull_request(self, session_id: str) -> dict[str, Any] | None:
        """Read the latest PR delivered by a familiar, using its persisted landing event."""
        self._first_use()
        delivery = await self.ledger.last_event_in(session_id, "landed", text_field="pr_url")
        if delivery is None:
            return None
        status = await self.task_agents.worktrees.pull_request_status(delivery["pr_url"])
        return {key: value for key, value in status.items() if key != "auto_repair_checks_failed"} if status else None

    async def resolve_worktree_conflict(
        self, tree_id: str, path: str, *, choose: Literal["worktree", "project"] = "worktree"
    ) -> dict[str, Any]:
        """Explicitly settle a non-text or structural conflict in a working copy; see ``TreeWork.resolve_tree_conflict``."""
        self._first_use()
        return await self.task_agents.resolve_tree_conflict(tree_id, path, choose=choose)

    async def discard_worktree(self, tree_id: str) -> dict[str, Any]:
        """Remove a git worktree with what it holds, as the user asks; see ``TreeWork.discard_tree``."""
        self._first_use()
        return await self.task_agents.discard_tree(tree_id)

    async def keep_worktree(self, tree_id: str) -> dict[str, Any]:
        """Leave a git worktree to the user, who sees to it personally; see ``TreeWork.keep_tree``."""
        self._first_use()
        return await self.task_agents.keep_tree(tree_id)

    async def landing_settings(self) -> dict[str, Any]:
        """Return what the user set about landing, with how many git worktrees a project may have.

        ``{"mode": "auto" | "ask", "inspect": bool, "beside": "ask" | "open" | "queue",
        "worktrees_per_project": int}`` (``landing_settings.py``). The last is no setting of the user's:
        it is for a page to say when a project has as many as it may
        (those the user sees to personally count, ``worktrees()`` lists
        them), which is when its next task agent works in the project's
        directory in its turn and a team is not started.
        """
        from config.nekopower_settings import WORKTREES_PER_PROJECT

        return {**await self.task_agents.landing.get(), "worktrees_per_project": WORKTREES_PER_PROJECT}

    async def set_landing_settings(
        self, *, mode: Any = None, inspect: Any = None, beside: Any = None
    ) -> dict[str, Any]:
        """Set what is given of the landing settings and return them as they stand.

        ``mode``: ``auto`` (what a task agent changed in its git
        worktree is merged into the project's directory when its
        commission is done) or ``ask`` (it waits there for the user to
        say so); ``inspect``: whether an inspector looks at what was
        changed before every landing; ``beside``: what becomes of work
        that waits for a member busy with something else, in a project
        without a leader: ``ask`` (the user is asked whether another
        member is to do it in a git worktree of its own), ``open``
        (another does, with nobody asked) or ``queue`` (it waits).
        Raises ``ValueError("bad_mode")``, ``ValueError("bad_inspect")``
        or ``ValueError("bad_beside")``.
        """
        from config.nekopower_settings import WORKTREES_PER_PROJECT

        stands = await self.task_agents.landing.put(mode=mode, inspect=inspect, beside=beside)
        return {**stands, "worktrees_per_project": WORKTREES_PER_PROJECT}

    async def derive_leader(self, project: str, lanlan_name: str) -> dict[str, Any]:
        """Give a project a leader for one character, as the user asks; returns ``{"session_id", "made"}``.

        From then on the project's commissions come to the leader, but
        for those that plainly go on with a member's own work
        (``orchestrator.settle``); it hands them out and does none of the
        work. The task agents the project has are its members. It is told where the project stands
        with the first commission that opens in it, from what is on
        record: no model is asked. A project that has a leader keeps it
        (``made`` is False). Raises ``ValueError("no_character")``, and
        ``LookupError`` for a project that is not there (or is archived).
        """
        if not isinstance(lanlan_name, str) or not lanlan_name.strip():
            raise ValueError("no_character")
        # With the lock a project's record and its sessions are written under: none is made
        # between a look at the project and the write of where it works.
        async with self._project_lock:
            session, made = await self.task_agents.families.derive_leader(lanlan_name.strip(), project)
        if made:
            # The model it is sent to, by its preset, as it is made.
            await self.task_agents.settle_model(session)
        # What the user was being asked about a leader for this project is answered by this:
        # taken back, and the commissions it held are placed as things stand (with the leader).
        for commission_id in self.task_agents.leader_asks_moot(lanlan_name.strip(), project):
            try:
                await self.answer(commission_id, "", choice="deny")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the question stays, and the user answers it
                logger.warning("taking back what was asked about a leader for commission %s failed", commission_id, exc_info=True)
        return {"session_id": session.id, "made": made}

    async def set_project_workdir(self, project: str, workdir: str) -> dict[str, Any]:
        """Change where the task agents of a project work, as the user asks; returns the project as a page shows it.

        ``workdir`` is a directory that is there, given whole (not relative
        to anything), and not one the host keeps its own things in. The
        project's record and the sessions of the project that are its own
        (not the ones a task agent started, which work where they were
        sent) are written: the next commission starts there, and is told
        that the directory is another. Nothing is moved; what was in the
        old directory stays there.

        Raises ``LookupError`` for a project that is not there (or is
        archived), ``ValueError`` with a code for a directory that will not
        do (``not_absolute``, ``not_a_directory``, ``host_directory``),
        ``ProjectUnreadable`` for a project whose record cannot be read,
        and ``ProjectBusy`` while something is at work in the project.
        """
        wanted = await self._working_directory(workdir)
        # Carried through once begun, also when whoever asked for it goes away meanwhile: its two
        # writes are both made or both undone, with the lock held until then.
        # None begins once the host is shutting down: those under way are waited for before the
        # ledger is closed (``_settle_changes``), and one begun after that look would not be.
        if self._shut_down:
            raise HostShuttingDown("the host is shutting down")
        change = asyncio.ensure_future(self._change_project_workdir(project, wanted))
        self._changes.add(change)
        change.add_done_callback(self._changes.discard)
        return await asyncio.shield(change)

    async def _change_project_workdir(self, project: str, wanted: Path) -> dict[str, Any]:
        """Write what ``set_project_workdir`` was asked for; see there."""
        # One change at a time, and none while a task agent is being made for the user: the
        # sessions and the project's record end up saying the same directory. (And none of its
        # worktrees the user sees to personally is landed while it is half way.)
        async with self._project_lock, self.task_agents.project_changing(project):
            # Before anything is moved: a record that cannot be read cannot be written either
            # (``_project_to_change`` refuses), and the sessions would be moved for nothing.
            kept, readable = await self.space.read_project(project)
            if kept is None:
                raise LookupError(project)
            if not readable:
                raise ProjectUnreadable(project)
            busy = await self._project_busy(project)
            if busy is not None:
                raise ProjectBusy(busy)
            # The project's own sessions of every character first, looked at once more and written in
            # one go: each starts from the directory it keeps, so a commission that begins from here
            # on begins in the new one, and one that began since the look above stops the change.
            # (Where its leaders work, of every character: a member one of them handed work to works there.)
            led = await self.ledger.find_sessions(project=project, kind="project", commissions_each=0)
            leaders = [(row.session.id, row.session.workdir) for row in led]
            before = await self.ledger.move_project(
                project, str(wanted), moves=self._moves_with(project, kept.workdir, leaders)
            )
            if before is None:
                # Something began in it since the look above: said by what it is.
                raise ProjectBusy("tree_not_landed" if await self.ledger.trees_pending(project) else "at_work")
            # The record is written second: not written, the sessions go back, so that nothing is half changed.
            try:
                changed = await self.space.set_project_workdir(project, str(wanted))
            except BaseException:
                await self._undo_project_move(project, before, str(wanted))
                raise
            if changed is None:
                await self._undo_project_move(project, before, str(wanted))
                raise LookupError(project)
            return changed.to_json()

    def _moves_with(
        self, project: str, was: str | None, leaders: Sequence[tuple[str, str | None]] = ()
    ) -> Callable[[str, str | None], bool]:
        """Return what says whether a member of a project moves when the project is given another directory.

        Given the member's id and where it works. It moves when it works
        where the project did (``was``), in no directory of its own yet,
        or in the one the host gave it as a session of this project,
        having none to give it of the project's: its own, or that of
        one of the project's ``leaders`` (each with where it works on
        record), which is where a member works that a leader handed a
        commission to while the project had no directory (and the
        leader moves). Where the leader works on record counts as well
        as what the host would give it now: the two differ once the
        data root was moved by hand. It stays when it works
        anywhere else: it was a session of its own before it became the
        project's (a family is made of such), and its files are there.
        """
        import os

        def same(first: str, second: str) -> bool:
            return os.path.normcase(os.path.normpath(first)) == os.path.normcase(os.path.normpath(second))

        def moves(session_id: str, workdir: str | None) -> bool:
            if not workdir or (was and same(workdir, was)):
                return True
            if any(place and same(workdir, place) for _leader, place in leaders):
                return True
            for given_to in (session_id, *(leader for leader, _place in leaders)):
                try:
                    if same(workdir, str(self.paths.work_dir(given_to, project))):
                        return True
                except ValueError:
                    continue
            return False

        return moves

    async def _undo_project_move(self, project: str, before: dict[str, str | None], wanted: str) -> None:
        """Put a project's sessions back where they worked, after its record could not be written.

        Not when the record says ``wanted`` after all: a write that was
        given up or failed after the record was on disk did change it,
        and the sessions are right as they are. Nor when the record
        cannot be read to tell. A session in which
        something began meanwhile is left where it is (``Ledger.restore_project``).
        """
        try:
            # ``read_project`` and not ``get_project``: the latter shows a project whose file
            # cannot be read by its name alone, with no working directory, as if nothing were written.
            kept, readable = await self.space.read_project(project)
        except Exception as exc:  # noqa: BLE001 - whatever keeps the record from being read
            kept, readable = None, False
            logger.debug("the record of a project could not be read (exc_type=%s)", type(exc).__name__)
        if not readable:
            # Not known whether it was written: the sessions are left where they were put
            # sooner than put back under a record that may say the new directory.
            logger.warning(
                "where a project works could not be recorded, and its record cannot be read to tell "
                "whether it was: its sessions stay in the directory asked for"
            )
            return
        if kept is not None and kept.workdir == wanted:
            return
        left = await self.ledger.restore_project(before, wanted)
        if left:
            logger.warning(
                "where a project works could not be recorded and %d of its sessions began work meanwhile: "
                "they stay in the directory asked for", len(left),
            )

    def places(self) -> list[dict[str, Any]]:
        """Return where the host keeps what, for showing it: ``key`` and ``path``, in the order shown."""
        from nekopower.acp.account_book import STAYED

        root = self.paths.root()
        return [
            {"key": "task_agents", "path": str(root / "task_agents")},
            {"key": "space", "path": str(self.paths.space().root)},
            {"key": "dsh", "path": str(self.paths.dsh())},
            {"key": "agents", "path": str(self.paths.agents())},
            {"key": "browser_profile", "path": str(root / "browser_profile")},
            {"key": "browser_headless_profile", "path": str(root / "browser_headless_profile")},
            {"key": "worktrees", "path": str(self.paths.worktrees_dir())},
            # What was put aside for accounts that are removed: the host never removes it, so the user is to find it.
            {"key": "account_backups", "path": str(self.paths.familiar_accounts() / STAYED)},
        ]

    # -- disk space management --------------------------------------------

    async def _project_workdir(self, project: str) -> str | None:
        """Return where a project that is not archived works, None where nothing is set."""
        record, _readable = await self.space.read_project(project)
        return record.workdir if record is not None else None

    async def _project_workdirs(self) -> list[tuple[str, str]]:
        """Return the name and the directory of each project that is not archived and has one."""
        return [
            (project.name, project.workdir)
            for project in await self.space.list_projects(include_archived=False)
            if project.workdir
        ]

    async def _cron_has_room(self, job: CronJob) -> bool:
        """Whether the disks a scheduled job would work on have room; the user is told when they do not."""
        session = await self.ledger.get_session(job.session_id) if job.session_id else None
        # Only one it would run in (``_dispatch_cron_job``): where a session
        # that takes no more work once worked is no reason to hold it back.
        if session is not None and (
            (job.project is not None and job.project != session.project)
            or not await self.ledger.session_alive(session)
        ):
            session = None
        workdir = session.workdir if session is not None else None
        if session is None and job.project is None:
            # It is given the project its words name, once it is filed
            # (``Families.decide``): looked for here, where nothing is filed yet.
            try:
                named = await self.space.project_named(job.prompt)
                workdir = named.workdir if named is not None else None
            except Exception:  # noqa: BLE001 - as one that names none
                logger.warning("looking for the project cron job %s names failed", job.id, exc_info=True)
        short = await self.disk_gate.refuse(
            job.lanlan_name or "default",
            project=job.project or (session.project if session is not None else None),
            directories=(workdir,),
        )
        return short is None

    async def _tell_low_disk(self, lanlan_name: str, short: DiskShortage) -> None:
        """Show the user on the HUD that a disk is too full for new work."""
        from config.prompts.prompts_nekopower_brain import (
            LOW_DISK_NOTICE_FALLBACK_EN,
            LOW_DISK_PROJECT_NOTICE_FALLBACK_EN,
        )

        words = short.words()
        key, fallback = (
            ("lowDisk", LOW_DISK_NOTICE_FALLBACK_EN) if short.data else ("lowDiskProject", LOW_DISK_PROJECT_NOTICE_FALLBACK_EN)
        )
        text = fallback.format(**words)
        await self.reporter.note(
            lanlan_name,
            about="low_disk",
            text=text,
            ui_notice={"parts": [{"key": f"agent.hudNotice.{key}", "params": words, "fallback": text}]},
        )

    async def disk_overview(self) -> dict[str, Any]:
        """Return how the disks NekoPower works on stand, cheaply enough to be asked for over and over."""
        return await self.disk_gate.overview()

    async def storage_overview(self) -> dict[str, Any]:
        """Return a disk space breakdown, cleanable worktrees and working dirs, and retention settings."""
        return await self.storage.overview()

    async def storage_settings(self) -> dict[str, Any]:
        """Return automatic cleanup settings with defaults and bounds."""
        return await self.storage.settings.describe()

    async def set_storage_settings(
        self,
        *,
        auto_clean_work_dirs: Any = None,
        work_dir_kept_days: Any = None,
        auto_clean_worktrees: Any = None,
        worktree_kept_days: Any = None,
    ) -> dict[str, Any]:
        """Persist updated automatic cleanup settings and return them as they stand."""
        return await self.storage.settings.put(
            auto_clean_work_dirs=auto_clean_work_dirs,
            work_dir_kept_days=work_dir_kept_days,
            auto_clean_worktrees=auto_clean_worktrees,
            worktree_kept_days=worktree_kept_days,
        )

    async def clean_work_dirs(self, ids: list[str]) -> dict[str, Any]:
        """Clean the specified host-owned ``work/`` directories, refusing any that are in use."""
        return await self.storage.clean_work_dirs(ids)

    async def clean_worktrees(self, ids: list[str]) -> dict[str, Any]:
        """Clean tracked left-over worktrees, retry ``discarding`` ones, or remove orphans."""
        return await self.storage.clean_worktrees(ids)

    async def clean_transcripts(self, mode: str = "expired", seen: Any = None) -> dict[str, Any]:
        """Clean expired session transcripts (``expired``), inactive tool output caches (``outputs``) or the files handed over that the user was told of (``handed``, ``seen``)."""
        return await self.storage.clean_transcripts(mode, seen)

    async def resolve_storage_open_path(self, kind: str, item_id: str) -> Path:
        """Resolve a storage item id to a directory path that may be opened in the file manager."""
        return await self.storage.resolve_open_path(kind, item_id)

    # -- space inspection and cron jobs -----------------------------------

    def _cron_enabled(self) -> bool:
        if self._shut_down or self.cron.holding:
            return False
        if self._enabled_switch is not None and not self._enabled_switch():
            return False
        if self._task_agents_enabled is not None and not self._task_agents_enabled():
            return False
        return True

    async def _dispatch_cron_job(
        self,
        job: CronJob,
        missed: int,
        manual: bool,
        still_wanted: Callable[[], bool] | None = None,
    ) -> str | None:
        """File and submit a commission for a due (or manually triggered) cron job."""
        cron_gen = self.cron.generation
        queued_edit_rev = self.ledger.cron_user_edit_rev(job.id)
        queued_disable_rev = self.ledger.cron_manual_disable_rev(job.id)

        def wanted() -> bool:
            if self._shut_down:
                return False
            if still_wanted is not None and not still_wanted():
                return False
            if not self._cron_enabled():
                return False
            if manual:
                if not self.ledger.cron_exists_cached(job.id):
                    return False
                return True
            if self.cron.in_resume_buffer():
                return False
            if not self.ledger.cron_claim_live(
                job.id, job.claim_token, job.schedule_revision, float(self.cron._clock())
            ):
                return False
            return True

        def queued_wanted() -> bool:
            # Permanent invalidation only: shutdown, stop-all, deleted/rescheduled/
            # explicitly-disabled job, or expiry. Temporary pauses (NekoPower off
            # or sleep-resume buffer) are checked by ``queued_ready`` instead so
            # already-claimed one-shot reminders stay queued until resumed.
            if self._shut_down or self.cron.is_stopped_since(cron_gen):
                return False
            if manual:
                if queued_disable_rev is None:
                    return False
                return self.ledger.cron_manual_queued_live(job.id, queued_disable_rev)
            if queued_edit_rev is None:
                return False
            return self.ledger.cron_queued_live(job.id, queued_edit_rev, float(self.cron._clock()))

        def queued_ready() -> bool:
            if not self._cron_enabled() or not self.cron.is_enabled():
                return False
            if not manual and self.cron.in_resume_buffer():
                return False
            return True

        if not wanted():
            return None
        dispatch_text = job.prompt
        if missed > 0:
            dispatch_text = (
                f"[Scheduled run catch-up: {missed} earlier occurrence(s) missed while offline or asleep.]\n"
                f"{job.prompt}"
            )
        target_session_id: str | None = None
        target_project = job.project
        if job.session_id:
            session = await self.ledger.get_session(job.session_id)
            if session is not None and await self.ledger.session_alive(session):
                if target_project is None or target_project == session.project:
                    target_session_id = session.id
                    if target_project is None:
                        target_project = session.project
        if not wanted():
            return None
        lanlan_name = job.lanlan_name or "default"
        cid = new_commission_id()

        async def _cancel_unstarted() -> None:
            with contextlib.suppress(Exception):
                current = await self.ledger.get(cid)
                if current is not None and current.status not in ENDED_STATUSES:
                    await self.ledger.transition(cid, "cancelled", reason="everything was stopped")

        mark_handed_over = getattr(still_wanted, "mark_handed_over", None)
        report_launch_result = getattr(still_wanted, "report_launch_result", None)
        handed_over = False
        prompt_sent = False

        def on_handoff() -> None:
            nonlocal handed_over
            handed_over = True
            if mark_handed_over is not None:
                mark_handed_over()

        async def on_launch_result(started: bool, retryable: bool = False) -> None:
            nonlocal prompt_sent
            if started:
                prompt_sent = True
            else:
                await _cancel_unstarted()
            if report_launch_result is not None:
                await report_launch_result(started, cid if (started or not retryable) else None, retryable=retryable)

        claim_check = None if manual else (job.id, job.claim_token, job.schedule_revision, self.cron._clock)
        try:
            commission = await self.ledger.create_if_wanted(
                wanted=wanted,
                cron_claim_check=claim_check,
                id=cid,
                lanlan_name=lanlan_name,
                title=job.name,
                dispatch_text=dispatch_text,
                user_text="",
                source="cron",
                route="task_agent",
                project=target_project,
                session_id=target_session_id,
                delivery=job.delivery,
            )
            if commission is None:
                return None
            if not wanted():
                await _cancel_unstarted()
                return None
            submitted = await self.task_agents.submit(
                commission,
                still_wanted=wanted,
                queued_still_wanted=queued_wanted,
                queued_still_ready=queued_ready,
                on_handoff=on_handoff,
                on_launch_result=on_launch_result,
            )
        except asyncio.CancelledError:
            if not handed_over:
                await asyncio.shield(_cancel_unstarted())
            raise
        except Exception:
            if not handed_over:
                await _cancel_unstarted()
            raise
        if not submitted:
            if prompt_sent:
                return commission.id
            await _cancel_unstarted()
            return None
        return commission.id

    async def space_status(self, project: str | None = None) -> dict[str, Any]:
        """Return space consolidation and review status for observability."""
        return await self.space_keeper.status(project)

    async def tidy_space(self, project: str | None = None) -> dict[str, Any]:
        """Trigger an immediate consolidation pass for one layer or all layers."""
        outcome = await self.space_keeper.tidy_now(project)
        return {**outcome, "status": await self.space_keeper.status(project)}

    async def confirm_space_entry(self, entry_id: str, project: str | None = None) -> dict[str, Any] | None:
        """Promote a pending entry or restore an expired entry back to active."""
        entry = await self.space.confirm_entry(entry_id, project)
        return entry.to_json() if entry is not None else None

    async def unremove_space_note(self, title: str, project: str | None = None) -> bool:
        """Remove a title from ``notes.json``'s removed blacklist."""
        return await self.space.unremove_note(title, project)

    async def list_cron_jobs(self, *, lanlan_name: str | None = None, enabled_only: bool = False) -> list[CronJob]:
        """Return persisted cron jobs."""
        return await self.cron.list_jobs(lanlan_name=lanlan_name, enabled_only=enabled_only)

    async def create_cron_job(self, **kwargs: Any) -> CronJob:
        """Create and schedule a new cron job."""
        self._first_use()
        return await self.cron.create_job(**kwargs)

    async def update_cron_job(self, job_id: str, **changes: Any) -> CronJob | None:
        """Update an existing cron job."""
        self._first_use()
        return await self.cron.update_job(job_id, **changes)

    async def delete_cron_job(self, job_id: str) -> bool:
        """Delete a cron job by id."""
        return await self.cron.delete_job(job_id)

    async def run_cron_job_now(self, job_id: str) -> dict[str, Any] | None:
        """Trigger a cron job immediately."""
        self._first_use()
        return await self.cron.run_now(job_id)

    # -- upkeep -----------------------------------------------------------

    def invalidate_capabilities(self) -> None:
        """Note that a plugin started, stopped, reloaded, was installed or removed.

        Safe to call from any thread; the next read fetches the list again.
        """
        self.registry.invalidate()

    def attach_report_sender(self, send_report: SendReport | None) -> None:
        self.outbox.attach(send_report)

    @property
    def closed(self) -> bool:
        """True once ``shutdown`` has finished every step."""
        return self._shutdown_task is not None and self._shutdown_task.done()

    async def notify_system_resume(self, *, buffer_seconds: float | None = None) -> dict[str, Any]:
        """Handle an OS wake/resume notification: arm settle buffers and refresh the external HTTP pool."""
        from utils.http.external_client import areset_external_http_client

        wakes_buf = self.wakes.notify_system_resume(buffer_seconds=buffer_seconds)
        cron_buf = self.cron.notify_system_resume(buffer_seconds=buffer_seconds)
        try:
            await areset_external_http_client()
        except Exception:  # noqa: BLE001 - best-effort pool reset
            logger.debug("resetting external HTTP pool on system resume failed", exc_info=True)
        return {
            "ok": True,
            "wakes_buffer_seconds": wakes_buf,
            "cron_buffer_seconds": cron_buf,
        }

    async def shutdown(self) -> None:
        """Stop task agents, the gateway and background work, and close the ledger.

        The steps run in a task of their own. A caller that is cancelled stops
        waiting, but the steps still finish; calling again waits for them.
        """
        if self._shutdown_task is None:
            self._shut_down = True
            self._shutdown_task = asyncio.ensure_future(self._shutdown_steps())
        await asyncio.shield(self._shutdown_task)

    async def _settle_changes(self) -> None:
        """Wait for the changes of where a project works that have begun; what they raise is theirs to tell."""
        if self._changes:
            await asyncio.gather(*list(self._changes), return_exceptions=True)

    async def _release_builtins(self) -> None:
        """Give the desktop and the browser back and let the provider clean up after them."""
        self.leases.release_all()
        await self.leases.settle()

    async def _shutdown_steps(self) -> None:
        steps = (
            # First: a change of where a project works that is under way is carried
            # through (or undone) while the ledger it writes to is still open.
            ("changes under way", self._settle_changes),
            # Before the task agents are stopped: every commission that ends
            # by that would start work for the space that is then cut off.
            ("task agent space, no new work", self.space_keeper.stand_down),
            # Before everything that takes a while: nothing is woken, and no
            # commission filed for a note, in a host that is shutting down
            # (the task brain waits for the stops under way to finish, and
            # what was handed over meanwhile would be ended with the rest).
            # What waits stays on record for the next run.
            ("wakes", self.wakes.close),
            ("cron", self.cron.close),
            ("external channels", self.channel_adapter.shutdown),
            ("governance reaper", self._stop_governance_reaper),
            ("PR worktree watch", self._stop_pr_worktree_watch),
            ("governance hooks", self.governance.aclose),
            ("dialogue channels", self.channels.close),
            ("task brain", self.brain.close),
            ("journal push", self._close_journal_hub),
            ("journal search", self._close_journal_search),
            ("sessions of other programs", self.outside.close),
            # What is being added to dsh is stopped and undone before dsh itself goes.
            ("plugins of dsh", self._dsh_driver.close_plugins),
            ("task_agents", self.task_agents.shutdown),
            ("accounts of the runtimes", self.accounts.close),
            ("journal full texts", self._close_journal_texts),
            ("built-in tools", self._release_builtins),
            ("gateway", self.gateway.stop),
            ("plugin runs", self.runner.aclose),
            ("short descriptions", self.short_descriptions.aclose),
            ("task agent space", self.space_keeper.aclose),
            ("outbox", self.outbox.close),
        )
        for name, step in steps:
            try:
                await step()
            except Exception:  # noqa: BLE001 - the remaining parts are still shut down
                logger.exception("shutting down the %s failed", name)
        closer = getattr(self._decision_llm, "aclose", None)
        if closer is not None:
            try:
                await closer()
            except Exception:  # noqa: BLE001 - closing clients is best effort
                logger.debug("closing the decision model clients failed", exc_info=True)
        try:
            await self.ledger.close()
        except Exception:  # noqa: BLE001 - nothing more can be done for it
            logger.exception("closing the ledger failed")
        # Copies whose record was still being written: with the ledger
        # closed that fails, and what was written of them is removed by
        # tasks of their own. Waited for, for no longer than they try: a
        # process that ends right after this would cut them off.
        try:
            await self.task_agents.forks_settled()
        except Exception:  # noqa: BLE001 - what is left is left; the host is shut down all the same
            logger.exception("waiting for the copies that were being put on record failed")
