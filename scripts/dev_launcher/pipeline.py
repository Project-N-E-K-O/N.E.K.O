"""The one place that knows the order: update, dependencies, frontend, backend."""

from __future__ import annotations

import dataclasses
import os
import threading
from collections.abc import Callable, Sequence

from launcher_core.frontend_bundles import (
    SOURCE_CONTRACT_ISSUE_CODES,
    STALE_ISSUE_CODES,
    rebuild_command_hint,
)

from utils.frontend_outputs import has_frontend_workspace

from . import backend as backend_mod
from . import frontend as frontend_mod
from . import gitops
from .config import LauncherConfig, without_implicit_sync
from .errors import Failure, build_failure
from .logbus import LogBus
from .state import LaunchState, StateLoadError, state_path
from .workspace import WORKSPACE_ROOT, install_project, workspace_inputs_changed

#: (title, detail) pushed to the window; the window owns everything visual.
StateSink = Callable[[str, str], None]

#: Failure kinds; the CLI maps them to exit codes.
KIND_REPO = "repo"
KIND_FRONTEND = "frontend"
KIND_STARTUP = "startup"
KIND_CANCELLED = "cancelled"

#: Cap consecutive storage-migration relaunches during startup so a broken migration
#: cannot spin forever.
MAX_STARTUP_RELAUNCHES = 3

#: Extra page origins the plugin server accepts for mutations (CSRF bootstrap).
#: Deliberately opt-in: the launcher points at it but never sets it.
PLUGIN_MUTATION_ORIGINS_ENV = "NEKO_PLUGIN_MUTATION_ALLOWED_ORIGINS"


@dataclasses.dataclass
class RunReport:
    repo: str = ""
    before: str = ""
    after: str = ""
    updated: bool = False
    route: str = ""
    diverged: bool = False
    deps_synced: bool = False
    frontend_action: str = ""
    frontend_degraded: bool = False
    frontend_issues: tuple[str, ...] = ()
    attached: bool = False
    ready: bool = False
    instance_id: str = ""
    ports: dict[str, int] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class PipelineResult:
    ok: bool
    report: RunReport
    failure: Failure | None = None
    backend: backend_mod.Backend | None = None
    dev_servers: list[frontend_mod.DevServer] = dataclasses.field(default_factory=list)
    kind: str = ""


@dataclasses.dataclass
class WorkPlan:
    """What this update owes, decided from the diff before any of it is attempted."""

    deps: bool = False
    frontend: bool = False
    node_projects: tuple[str, ...] = ()
    #: Packaged projects whose changed sources are served by Vite for now.
    deferred_build_projects: tuple[str, ...] = ()


class Pipeline:
    """Runs the startup sequence once. The UI may run it on a worker thread."""

    def __init__(
        self,
        config: LauncherConfig,
        bus: LogBus,
        *,
        on_state: StateSink | None = None,
        state: LaunchState | None = None,
    ) -> None:
        self.config = config
        self.bus = bus
        self._on_state = on_state
        self._cancel = threading.Event()
        self.backend: backend_mod.Backend | None = None
        self.dev_servers: list[frontend_mod.DevServer] = []
        self._state = state if state is not None else LaunchState()
        self._load_saved_state = state is None
        self._state_file = state_path(config)
        self._launch_config = config
        self._node_install_results: dict[str, bool] = {}

    def state(self, title: str, detail: str = "") -> None:
        if self._on_state is not None:
            try:
                self._on_state(title, detail)
            except Exception:
                # A closed window must never break the pipeline.
                pass

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # -- cleanup --------------------------------------------------------- #

    def stop_backend(self) -> None:
        if self.backend is not None and not self.backend.attached:
            self.backend.stop()

    def stop_dev_servers(self) -> None:
        frontend_mod.stop_dev_servers(self.dev_servers, self.bus)
        self.dev_servers = []

    def stop_all(self) -> None:
        try:
            self.stop_backend()
        finally:
            self.stop_dev_servers()

    def _cancelled_result(self, report: RunReport) -> PipelineResult:
        report.ready = False
        self.stop_all()
        return PipelineResult(ok=False, report=report, failure=build_failure("已取消"), kind=KIND_CANCELLED)

    # -- helpers --------------------------------------------------------- #

    def _save_state(self) -> None:
        self._state.save(self._state_file)

    def _record_deps_result(self, project: str, installed: bool) -> None:
        """Persist the retry flag for one frontend project as soon as it is known."""
        if installed:
            self._state.node_deps_pending.pop(project, None)
        else:
            self._state.node_deps_pending[project] = True
        self._save_state()

    def _pending_node_projects(self, plan: WorkPlan, *, dry_run: bool) -> list[str]:
        """Projects owed an npm install: this diff plus earlier flags, minus departed ones.

        A flagged project whose ``package.json`` is gone can never be installed; it is
        dropped from the record instead of blocking every later build.
        """
        repo = self.config.repo.path
        pending: list[str] = []
        normalized: dict[str, bool] = {}
        for name in dict.fromkeys(
            [*plan.node_projects, *(p for p, v in self._state.node_deps_pending.items() if v)]
        ):
            if not (frontend_mod.project_directory(repo, name) / "package.json").is_file():
                continue
            project = install_project(repo, name)
            if project not in normalized:
                pending.append(project)
                normalized[project] = True
        # Older state records carry member paths. Consume them as one root
        # obligation even when the Vite server owning that path is now disabled.
        if not dry_run and self._state.node_deps_pending != normalized:
            self._state.node_deps_pending = normalized
            self._save_state()
        return pending

    def _install_before_build(self, projects: Sequence[str], *, dry_run: bool) -> bool:
        """Reinstall the owed node dependencies; False means the build must be skipped.

        It is skipped when an install failed or the run was cancelled meanwhile.

        Shared dependencies need to be ready before any packaged frontend and
        must not be installed again when Vite starts later in this same run.
        """
        if dry_run:
            return True
        if not self._state.frontend_pending:
            # Persist the build obligation before clearing node_deps_pending.
            self._state.frontend_pending = True
            self._save_state()
        repo = self.config.repo.path
        if (
            has_frontend_workspace(repo)
            and WORKSPACE_ROOT not in projects
            and frontend_mod.uses_default_build_script(self.config)
        ):
            if frontend_mod.node_install_needed(repo):
                projects = (WORKSPACE_ROOT, *projects)
                self._record_deps_result(WORKSPACE_ROOT, False)
            else:
                self._node_install_results[WORKSPACE_ROOT] = True
        deps_ok = True
        for relative in projects:
            if self.cancelled:
                break
            installed = frontend_mod.ensure_node_dependencies(
                frontend_mod.project_directory(self.config.repo.path, relative),
                self.bus,
                timeout=self.config.frontend.build_timeout_seconds,
                reinstall=True,
            )
            self._record_deps_result(relative, installed)
            self._node_install_results[relative] = installed
            deps_ok = deps_ok and installed
        if not deps_ok:
            self.bus.write("前端依赖安装失败，跳过本次构建（下次启动会重试）")
            return False
        if self.cancelled:
            # npm can take minutes; honour cancel() before starting a full build too.
            # frontend_pending stays set, so the next launch still builds.
            self.bus.write("已取消，跳过本次前端构建（下次启动会重试）")
            return False
        return True

    def _plan_work(self, paths: Sequence[str]) -> WorkPlan:
        """Decide what the update owes, from the diff alone.

        Every step below can be skipped (a reused backend, ``--no-launch``) or
        interrupted (Ctrl+C during ``uv sync`` or a build). Recording the obligation
        up front means the next launch retries it instead of trusting an environment
        it has no way to tell is stale.
        """
        config = self.config
        repo = config.repo.path
        dev_mode = config.frontend.mode == "dev"
        served = frontend_mod.dev_server_projects(repo, config.frontend.dev_servers) if dev_mode else ()
        # Vite serves its configured projects directly. Other changed build inputs
        # still require a full build; changes inside served projects can be deferred.
        frontend = (
            frontend_mod.static_frontend_changed(paths, served)
            if dev_mode
            else frontend_mod.frontend_files_changed(paths)
        )
        if has_frontend_workspace(repo) and workspace_inputs_changed(paths):
            # A change to a served member's dependencies can affect hoisting
            # and the build tool versions of the packaged siblings.
            frontend = True
        deferred: tuple[str, ...] = ()
        if served and not frontend:
            changed = tuple(path for path in paths if frontend_mod.frontend_files_changed((path,)))
            deferred = tuple(project for project in served if any(path.startswith(f"{project}/") for path in changed))
        built = frontend_mod.dev_server_projects(repo, frontend_mod.BUILD_INSTALL_PROJECTS)
        projects = tuple(dict.fromkeys(install_project(repo, project) for project in (*served, *built)))
        return WorkPlan(
            deps=frontend_mod.needs_dependency_sync(paths),
            frontend=frontend,
            node_projects=tuple(
                project
                for project in projects
                if frontend_mod.node_dependencies_stale(paths, project)
            ),
            deferred_build_projects=deferred,
        )

    def _deferred_build_due_in_dev_mode(self) -> bool:
        projects = self._state.deferred_build_projects
        if projects is None:
            return True  # Legacy state cannot tell us which project needs the build.
        if not projects:
            return False
        config = self.config
        served = frontend_mod.dev_server_projects(config.repo.path, config.frontend.dev_servers)
        return not set(projects).issubset(served)

    def _excluded_dev_bundles(self) -> tuple[str, ...]:
        """Bundle names currently served live by Vite dev servers in dev mode."""
        return frontend_mod.excluded_dev_bundles(self.config)

    def _validate_served_bundles(
        self,
        *,
        exclude_freshness_bundles: Sequence[str] | None = None,
    ) -> frontend_mod.BundleValidationReport:
        """Validate dist presence, freshness, and template contracts for served bundles."""
        repo = self.config.repo.path
        outputs_missing = frontend_mod.frontend_outputs_missing(repo)
        excluded_freshness = (
            self._excluded_dev_bundles()
            if exclude_freshness_bundles is None
            else tuple(exclude_freshness_bundles)
        )
        validation = frontend_mod.validate_frontend_bundles(
            repo,
            check_missing=outputs_missing,
            check_freshness=True,
            check_templates=True,
            exclude_freshness_bundles=excluded_freshness,
        )
        if outputs_missing and validation.ok:
            validation = frontend_mod.synthetic_missing_outputs_report(repo)
        return frontend_mod.check_tutorial_audio(validation)

    def _enforce_unserved_dev_bundles(
        self,
        config: LauncherConfig,
        report: RunReport,
        *,
        started_dev_bundles: Sequence[str],
        reason_prefix: str,
        allow_stale: bool = False,
    ) -> PipelineResult | None:
        """Re-validate dev bundles that ended up without a running Vite dev server.

        When ``allow_stale`` is True (attaching to an already-running backend where
        Vite is intentionally skipped), ``stale_bundle`` issues on dev bundles are
        degraded to high-visibility warnings rather than aborting, while missing
        outputs and template/manifest contract mismatches still follow
        ``config.frontend.on_build_failure``.
        """
        if config.frontend.mode != "dev":
            return None
        expected_dev_bundles = self._excluded_dev_bundles()
        started_set = set(started_dev_bundles)
        unserved = tuple(bundle for bundle in expected_dev_bundles if bundle not in started_set)
        if not unserved:
            return None
        unserved_set = set(unserved)
        validation = self._validate_served_bundles(exclude_freshness_bundles=tuple(started_set))
        unserved_issues = tuple(issue for issue in validation.issues if issue.bundle in unserved_set)
        if not unserved_issues:
            for warning in validation.warnings:
                if any(warning.startswith(f"{bundle} ") for bundle in unserved_set):
                    self.bus.write(f"提示：{warning}")
            return None
        unserved_report = frontend_mod.BundleValidationReport(
            root=validation.root,
            issues=unserved_issues,
            checked_bundles=unserved,
            skipped=False,
        )
        issue_lines = frontend_mod.format_bundle_issues(unserved_report)
        report.frontend_degraded = True
        combined_issues = list(report.frontend_issues)
        for line in issue_lines:
            if line not in combined_issues:
                combined_issues.append(line)
        report.frontend_issues = tuple(combined_issues)
        hint = rebuild_command_hint()
        unserved_label = ", ".join(unserved)
        hard_issues = tuple(issue for issue in unserved_issues if issue.code not in STALE_ISSUE_CODES)
        if allow_stale and not hard_issues:
            self.bus.write(
                f"警告：{reason_prefix}（未由 Vite 热服：{unserved_label}），"
                "对应静态产物落后于当前源码，复用既有后端将加载旧产物："
            )
            for line in issue_lines:
                self.bus.write(f"  - {line}")
            self.bus.write(f"提示：如需生效最新改动，请手动运行 {hint} 或重启以拉起 Vite dev server。")
            return None
        self.bus.write(
            f"{reason_prefix}（未由 Vite 热服：{unserved_label}），且对应静态产物未通过校验："
        )
        for line in issue_lines:
            self.bus.write(f"  - {line}")
        if config.frontend.on_build_failure == "fail":
            report.ready = False
            self.stop_all()
            self.bus.write(
                f"已中止启动。请修复 dev server 启动问题或运行 {hint} 重新构建静态产物，"
                "或在配置中设置 frontend.on_build_failure = 'warn' / 传入 --allow-degraded-frontend 以降级模式继续。"
            )
            detail = (
                f"{reason_prefix}（frontend bundle validation failed，未热服：{unserved_label}，"
                f"共 {len(unserved_issues)} 项）：\n"
                + "\n".join(f"- {line}" for line in issue_lines)
                + f"\n请修复 dev server 启动问题或运行 {hint} 重新构建；若需降级继续，请设置 "
                "frontend.on_build_failure = 'warn' 或传入 --allow-degraded-frontend。"
            )
            return self._fail(report, detail, kind=KIND_FRONTEND)
        self.bus.write(
            f"警告：{reason_prefix}，已按 on_build_failure='warn' 降级继续，未热服页面可能加载旧产物"
            f"（手动运行 {hint} 可更新静态产物）"
        )
        return None

    def _enforce_frontend_validation_policy(
        self,
        config: LauncherConfig,
        report: RunReport,
        validation: frontend_mod.BundleValidationReport,
    ) -> PipelineResult | None:
        """Apply ``config.frontend.on_build_failure`` to a failed validation report."""
        issue_lines = frontend_mod.format_bundle_issues(validation)
        report.frontend_degraded = True
        report.frontend_issues = issue_lines
        only_source_contract = bool(validation.issues) and all(
            issue.code in SOURCE_CONTRACT_ISSUE_CODES for issue in validation.issues
        )
        hint = rebuild_command_hint()
        if only_source_contract:
            self.bus.write("前端模板或 domain-sources.json 存在源码契约错误（重新构建无法修复）：")
        else:
            self.bus.write("前端产物校验未通过（缺失、过期或与模板 / domain manifest 不一致）：")
        for line in issue_lines:
            self.bus.write(f"  - {line}")
        if config.frontend.on_build_failure == "fail":
            if only_source_contract:
                remediation = "请检查并修正 templates/*.html 或 frontend/app-shell/domain-sources.json"
            else:
                remediation = f"请修复构建问题并运行 {hint}"
            self.bus.write(
                f"已中止启动。{remediation}，"
                "或在配置中设置 frontend.on_build_failure = 'warn' / 传入 --allow-degraded-frontend 以降级模式继续。"
            )
            detail = (
                f"前端产物校验未通过（frontend bundle validation failed，共 {len(validation.issues)} 项）：\n"
                + "\n".join(f"- {line}" for line in issue_lines)
                + f"\n{remediation}；若需强制降级启动，请设置 "
                "frontend.on_build_failure = 'warn' 或传入 --allow-degraded-frontend。"
            )
            return self._fail(report, detail, kind=KIND_FRONTEND)

        if only_source_contract:
            self.bus.write(
                "警告：已按 on_build_failure='warn' 降级继续启动，页面可能不可用"
                "（请检查并修正 templates/*.html 或 frontend/app-shell/domain-sources.json）"
            )
        else:
            self.bus.write(
                "警告：已按 on_build_failure='warn' 降级继续启动，页面可能不可用或加载旧代码"
                f"（下次启动会重试构建，或手动运行 {hint}）"
            )
        return None

    def _prepare_frontend(
        self,
        plan: WorkPlan,
        report: RunReport,
        *,
        dry_run: bool,
    ) -> PipelineResult | None:
        """Prepare static frontend dist bundles and enforce build-failure validation policy."""
        config = self.config
        pre_validation = self._validate_served_bundles()
        pre_only_source_contract = (not pre_validation.ok) and all(
            issue.code in SOURCE_CONTRACT_ISSUE_CODES for issue in pre_validation.issues
        )
        pending_projects = self._pending_node_projects(plan, dry_run=dry_run)

        if config.frontend.mode == "dev":
            report.frontend_action = "dev-server"
            deferred_build_due = self._deferred_build_due_in_dev_mode()
            # The backend still serves packaged frontends (app-shell, react-neko-chat,
            # and any bundle outside dev_servers). Build when outputs are missing/stale/
            # build-fixable, when a previous build failed, or when a deferred project left
            # dev_servers. Pure source-authored contract errors (manifest/template) skip
            # futile rebuilds and enforce on_build_failure directly.
            frontend_needed = (
                plan.frontend
                or (not pre_validation.ok and not pre_only_source_contract)
                or self._state.frontend_pending
                or deferred_build_due
            )
            if not frontend_needed:
                if pre_only_source_contract:
                    if dry_run:
                        self.bus.write("（模拟）前端模板或 domain-sources.json 存在源码契约错误（重新构建无法修复）：")
                        for line in frontend_mod.format_bundle_issues(pre_validation):
                            self.bus.write(f"  - {line}")
                        return None
                    return self._enforce_frontend_validation_policy(config, report, pre_validation)
                for warning in pre_validation.warnings:
                    self.bus.write(f"提示：{warning}")
                return None
            if deferred_build_due:
                self.bus.write("先前推迟的静态前端构建尚未完成，本次补构建")
            elif not pre_validation.ok and not plan.frontend:
                self.bus.write("检测到前端产物缺失、过期或与模板不一致，先构建一次：")
                for line in frontend_mod.format_bundle_issues(pre_validation):
                    self.bus.write(f"  - {line}")
            self.state("构建前端", "dev 模式需要一份静态产物，先构建一次")
        else:
            frontend_needed = (
                plan.frontend
                or (not pre_validation.ok and not pre_only_source_contract)
                or self._state.frontend_pending
                or self._state.static_build_stale
                or bool(pending_projects)
            )
            if not frontend_needed:
                if pre_only_source_contract:
                    report.frontend_action = "skipped"
                    if dry_run:
                        self.bus.write("（模拟）前端模板或 domain-sources.json 存在源码契约错误（重新构建无法修复）：")
                        for line in frontend_mod.format_bundle_issues(pre_validation):
                            self.bus.write(f"  - {line}")
                        return None
                    return self._enforce_frontend_validation_policy(config, report, pre_validation)
                for warning in pre_validation.warnings:
                    self.bus.write(f"提示：{warning}")
                report.frontend_action = "skipped"
                self.bus.write("前端源码无变化，跳过构建")
                return None
            if self._state.frontend_pending and not plan.frontend:
                self.bus.write("上次前端构建未完成，本次重试")
            if self._state.static_build_stale and not plan.frontend:
                self.bus.write("dev 模式期间的前端改动尚未构建，本次补构建")
            if not pre_validation.ok and not plan.frontend:
                self.bus.write("检测到前端产物缺失、过期或与模板不一致，触发重新构建：")
                for line in frontend_mod.format_bundle_issues(pre_validation):
                    self.bus.write(f"  - {line}")
            report.frontend_action = "build"
            self.state("构建前端", "前端源码有变化")

        deps_ok = self._install_before_build(pending_projects, dry_run=dry_run)
        if self._node_install_results.get(WORKSPACE_ROOT):
            built = deps_ok and frontend_mod.build_frontend(config, self.bus, dry_run=dry_run, workspace_prepared=True)
        else:
            built = deps_ok and frontend_mod.build_frontend(config, self.bus, dry_run=dry_run)
        if not dry_run:
            self._state.frontend_pending = not built
            if built:
                # This build refreshed every packaged output, including the
                # projects dev mode was serving directly.
                self._state.deferred_build_projects = ()
            self._save_state()

        if self.cancelled:
            return self._cancelled_result(report)

        if built or dry_run:
            report.frontend_degraded = False
            report.frontend_issues = ()
            return None

        # When launch is disabled (--no-launch), no Vite dev server will run,
        # so do not exempt Vite bundles from post-build freshness enforcement.
        post_validation = self._validate_served_bundles(
            exclude_freshness_bundles=() if not config.launch.enabled else None
        )
        if post_validation.ok:
            for warning in post_validation.warnings:
                self.bus.write(f"提示：{warning}")
            report.frontend_degraded = False
            report.frontend_issues = ()
            return None

        return self._enforce_frontend_validation_policy(config, report, post_validation)

    def _remind_plugin_mutation_origins(self, config: LauncherConfig) -> None:
        """Point to the actual Vite origin without changing the backend's trust settings."""
        plugin = next((server for server in self.dev_servers if server.name == "plugin-manager"), None)
        if plugin is None:
            return
        allowed = os.environ.get(PLUGIN_MUTATION_ORIGINS_ENV)
        if allowed is None:
            allowed = backend_mod.repo_dotenv(config.repo.path).get(PLUGIN_MUTATION_ORIGINS_ENV, "")
        origin = f"http://localhost:{plugin.port}"
        allowed_origins = {entry.strip().rstrip("/").lower() for entry in allowed.split(",")}
        if origin in allowed_origins or f"http://127.0.0.1:{plugin.port}" in allowed_origins:
            return
        self.bus.write(
            f"提示：当前开发来源 {origin} 未列入 {PLUGIN_MUTATION_ORIGINS_ENV}，"
            f"插件管理页的启动 / 停止 / 安装操作可能被来源校验拦下。"
            f"请在环境或检出目录 .env 的白名单中加入当前来源，例如 "
            f"{PLUGIN_MUTATION_ORIGINS_ENV}={origin}（启动器不会自动设置）"
        )

    def _record_plan(self, plan: WorkPlan) -> None:
        """Persist the plan before the first step runs; ``save`` is a no-op without a path."""
        changed = False
        if plan.deps and not self._state.deps_pending:
            self._state.deps_pending = True
            changed = True
        if plan.frontend and not self._state.frontend_pending:
            self._state.frontend_pending = True
            changed = True
        deferred = self._state.deferred_build_projects
        if plan.deferred_build_projects and deferred is not None:
            combined = tuple(sorted(set(deferred).union(plan.deferred_build_projects)))
            if combined != deferred:
                self._state.deferred_build_projects = combined
                changed = True
        for project in plan.node_projects:
            if not self._state.node_deps_pending.get(project):
                self._state.node_deps_pending[project] = True
                changed = True
        if changed:
            self._save_state()

    def _fail(
        self,
        report: RunReport,
        message: str,
        *,
        kind: str = KIND_STARTUP,
        exit_code: int | None = None,
        tail: int = 60,
    ) -> PipelineResult:
        failure = build_failure(message, exit_code=exit_code, log_tail=tuple(self.bus.tail(tail)))
        self.bus.write(f"启动失败：{message}")
        return PipelineResult(
            ok=False,
            report=report,
            failure=failure,
            backend=self.backend,
            dev_servers=list(self.dev_servers),
            kind=kind,
        )

    def run(self, *, dry_run: bool = False) -> PipelineResult:
        self._node_install_results.clear()
        config = self.config
        repo = config.repo.path
        report = RunReport(repo=str(repo))
        if self._load_saved_state:
            try:
                self._state = LaunchState.load(self._state_file)
            except StateLoadError as exc:
                return self._fail(report, str(exc), kind=KIND_REPO)

        if not gitops.is_git_checkout(repo):
            self.bus.write(f"仓库检查失败：{repo} 不是 git 仓库")
            return self._fail(
                report, f"not a git repository: {repo}", kind=KIND_REPO, tail=40
            )

        branch = config.repo.branch
        actual = gitops.current_branch(repo)
        report.before = gitops.current_head(repo)
        if not report.before:
            return self._fail(report, "无法确认当前 HEAD，未更新工作区", kind=KIND_REPO)
        self.bus.write(
            f"仓库：{repo}（分支 {branch}，当前 {actual or '?'}，HEAD {report.before[:9]}）"
        )
        if actual and actual not in {"HEAD", branch}:
            self.bus.write(f"注意：当前检出的是 {actual}，不是配置里的 {branch}")

        self.state("同步代码", f"{branch} · {report.before[:9]}")
        if config.recover_update:
            if not self._state.pending_update_base or self._state_file is None:
                return self._fail(report, "没有可恢复的更新基准", kind=KIND_REPO)
            self.bus.write("恢复更新待办：跳过 Git 更新，重新准备当前检出的依赖和前端")
            report.after = report.before
            paths: list[str] = []
            projects = frontend_mod.BUILD_INSTALL_PROJECTS
            if config.frontend.mode == "dev":
                projects = (*projects, *config.frontend.dev_servers)
            plan = WorkPlan(
                deps=True,
                frontend=True,
                node_projects=tuple(dict.fromkeys(
                    install_project(repo, project) for project in frontend_mod.dev_server_projects(repo, projects)
                )),
            )
        else:
            # Persist the pre-update HEAD before the fast-forward. A signal between the
            # fast-forward and _record_plan() would otherwise lose the work it brought in.
            if not dry_run and not self._state.pending_update_base:
                self._state.pending_update_base = report.before
                self._save_state()
            outcome = gitops.update_checkout(
                config,
                self.bus,
                dry_run=dry_run,
                on_progress=lambda text: self.state("同步代码", text),
            )
            report.after = outcome.after
            report.updated = outcome.updated
            report.route = outcome.route
            report.diverged = outcome.diverged
            diff_base = self._state.pending_update_base or outcome.before
            try:
                paths = gitops.changed_paths(repo, diff_base, outcome.after)
            except gitops.GitInspectionError as exc:
                # Keep the base on any ordinary failure. Only an explicit recovery
                # request can replace it with a conservative plan.
                return self._fail(
                    report,
                    f"无法读取更新差异，请重试；若旧基准无法找回，可用 --recover-update：{exc}",
                    kind=KIND_REPO,
                )
            plan = self._plan_work(paths)
        if not dry_run:
            # Written before the first step runs: whatever comes next may never happen
            # (reused backend, --no-launch, Ctrl+C), and a lost flag is never retried.
            self._record_plan(plan)
            if self._state.pending_update_base:
                self._state.pending_update_base = ""
                self._save_state()

        if self.cancelled:
            return self._cancelled_result(report)

        sync_failed = False
        if plan.deps or self._state.deps_pending:
            if self._state.deps_pending and not plan.deps:
                self.bus.write("上次依赖同步未完成，本次重试")
            self.state("同步依赖", "检测到 pyproject.toml / uv.lock 变化")
            report.deps_synced = frontend_mod.sync_dependencies(config, self.bus, dry_run=dry_run)
            sync_failed = not report.deps_synced
            if not dry_run:
                self._state.deps_pending = not report.deps_synced
                self._save_state()
        elif report.updated:
            self.bus.write("依赖文件无变化，跳过 uv sync")

        if self.cancelled:
            return self._cancelled_result(report)

        frontend_stop = self._prepare_frontend(plan, report, dry_run=dry_run)
        if frontend_stop is not None:
            return frontend_stop

        if self.cancelled:
            return self._cancelled_result(report)

        if not config.launch.enabled:
            self.bus.write("配置里关闭了启动")
            return PipelineResult(ok=True, report=report, dev_servers=[], kind="")

        launch_config = config
        if sync_failed:
            # The explicit sync already failed and we chose to keep the existing
            # environment; an implicit sync inside `uv run` would only fail again.
            launch_config = dataclasses.replace(
                config,
                launch=dataclasses.replace(
                    config.launch, command=without_implicit_sync(config.launch.command)
                ),
            )
            if launch_config.launch.command != config.launch.command:
                self.bus.write("依赖同步失败，本次以 uv run --no-sync 启动（沿用现有环境）")
        self._launch_config = launch_config
        backend = backend_mod.Backend(launch_config, self.bus)
        self.backend = backend
        self.state("启动后端", "正在拉起 N.E.K.O …")

        if dry_run:
            self.bus.write(f"（模拟）将启动：{' '.join(launch_config.launch.command)}")
            report.ready = True
            self.state("已就绪", "（模拟）")
            return PipelineResult(ok=True, report=report, dev_servers=list(self.dev_servers))

        if self.cancelled:
            return self._cancelled_result(report)
        snapshot = backend.try_attach()
        if self.cancelled:
            return self._cancelled_result(report)
        if snapshot is not None:
            # Reuse the verified snapshot: probing again could miss a service that
            # exited in between and still report success.
            report.attached = True
            report.ready = snapshot.ready
            report.instance_id = snapshot.instance_id
            report.ports = dict(backend.ports)
            if snapshot.ready:
                backend.attached = True
                self.bus.write("复用已在运行的后端，本次不启动前端 dev server")
                unserved_failure = self._enforce_unserved_dev_bundles(
                    launch_config,
                    report,
                    started_dev_bundles=(),
                    reason_prefix="复用已有后端，未启动前端 dev server",
                    allow_stale=True,
                )
                if unserved_failure is not None:
                    return unserved_failure
                self.state("已就绪", f"复用实例 {snapshot.instance_id[:8]}")
                return PipelineResult(
                    ok=True, report=report, backend=backend, dev_servers=[]
                )
            self.bus.write("复用实例在确认前失联，改为自行启动")

        return self._spawn_and_wait(
            backend, launch_config, report, paths=paths, dry_run=dry_run
        )

    def relaunch_backend(self) -> PipelineResult:
        """Spawn a fresh backend generation after a storage-migration restart.

        Skips git update, dependency sync, and frontend build: the checkout did not
        change, only the data directory did. Re-checks served bundle integrity so
        missing dist outputs or template/manifest mismatches enforce
        ``on_build_failure``, while ``stale_bundle`` is always degraded to a
        warning so in-progress source edits cannot strand a migrating backend
        offline.
        """
        config = self._launch_config
        report = RunReport(repo=str(config.repo.path))
        self.stop_dev_servers()
        validation = self._validate_served_bundles()
        degraded_stale_relaunch = False
        if validation.ok:
            for warning in validation.warnings:
                self.bus.write(f"提示：{warning}")
        else:
            issue_lines = frontend_mod.format_bundle_issues(validation)
            report.frontend_degraded = True
            report.frontend_issues = issue_lines
            hint = rebuild_command_hint()
            hard_issues = tuple(issue for issue in validation.issues if issue.code not in STALE_ISSUE_CODES)
            if not hard_issues:
                degraded_stale_relaunch = True
                self.bus.write("警告：存储迁移重启前检测到前端静态产物落后于源码，将继续重启后端（页面仍沿用旧产物）：")
                for line in issue_lines:
                    self.bus.write(f"  - {line}")
                self.bus.write(f"提示：如需生效最新前端改动，请手动运行 {hint} 重新构建。")
            else:
                only_source_contract = all(
                    issue.code in SOURCE_CONTRACT_ISSUE_CODES for issue in hard_issues
                )
                remediation = (
                    "请检查并修正 templates/*.html 或 frontend/app-shell/domain-sources.json"
                    if only_source_contract
                    else f"请运行 {hint} 重新构建静态产物"
                )
                self.bus.write("存储迁移重启前前端产物校验未通过（产物缺失或与模板 / domain manifest 不一致）：")
                for line in issue_lines:
                    self.bus.write(f"  - {line}")
                if config.frontend.on_build_failure == "fail":
                    self.bus.write(
                        f"已中止重启。{remediation}，"
                        "或在配置中设置 frontend.on_build_failure = 'warn' / 传入 --allow-degraded-frontend 以降级模式继续。"
                    )
                    detail = (
                        f"存储迁移重启前前端产物校验未通过（frontend bundle validation failed，共 {len(validation.issues)} 项）：\n"
                        + "\n".join(f"- {line}" for line in issue_lines)
                        + f"\n{remediation}；若需降级继续，请设置 "
                        "frontend.on_build_failure = 'warn' 或传入 --allow-degraded-frontend。"
                    )
                    return self._fail(report, detail, kind=KIND_FRONTEND)
                self.bus.write(
                    "警告：存储迁移重启前前端产物未通过校验，已按 on_build_failure='warn' 降级继续"
                    f"（{remediation}）"
                )
        backend = backend_mod.Backend(config, self.bus)
        if degraded_stale_relaunch:
            backend.skip_bundle_preflight = True
        self.backend = backend
        self.state("重启后端", "存储位置已变更，正在重新拉起 N.E.K.O …")
        self.bus.write("存储位置已变更，重新启动 N.E.K.O …")
        return self._spawn_and_wait(backend, config, report, paths=(), dry_run=False)

    def _spawn_and_wait(
        self,
        backend: backend_mod.Backend,
        config: LauncherConfig,
        report: RunReport,
        *,
        paths: Sequence[str],
        dry_run: bool,
    ) -> PipelineResult:
        relaunches = 0
        while True:
            if self.cancelled:
                return self._cancelled_result(report)
            try:
                backend.spawn()
            except OSError as exc:
                self.bus.write(f"启动失败：{exc}")
                self.stop_dev_servers()
                return self._fail(report, f"{exc}", tail=40)

            self.state("等待就绪", "等待后端启动完成")
            try:
                result = backend_mod.wait_until_ready(
                    backend,
                    config,
                    on_progress=lambda text: self.state("等待就绪", text),
                    should_stop=lambda: self.cancelled,
                )
            except BaseException:
                # The wait loop should not raise, but a crash here must not leave the
                # backend we spawned holding the ports for the next launch.
                self.stop_backend()
                self.stop_dev_servers()
                raise
            if self.cancelled:
                return self._cancelled_result(report)
            if result.relaunch:
                if relaunches < MAX_STARTUP_RELAUNCHES:
                    relaunches += 1
                    self.bus.write("启动期间存储位置已变更，重新启动 N.E.K.O …")
                    self.state("重启后端", "存储位置已变更，正在重新拉起 N.E.K.O …")
                    prev_skip_preflight = bool(getattr(backend, "skip_bundle_preflight", False))
                    backend = backend_mod.Backend(config, self.bus)
                    if prev_skip_preflight:
                        backend.skip_bundle_preflight = True
                    self.backend = backend
                    continue
                result = backend_mod.ReadyResult(
                    ready=False,
                    reason="存储迁移重启次数过多，未能就绪",
                    exit_code=result.exit_code,
                )
            break

        report.ready = result.ready
        report.attached = result.attached
        report.instance_id = result.instance_id
        report.ports = dict(result.ports)

        if not result.ready:
            text = result.reason or "启动未完成"
            # The backend we spawned is still alive on timeout; never leave it
            # holding the ports for the next launch.
            self.stop_all()
            return self._fail(report, text, exit_code=result.exit_code)

        if result.attached:
            backend.attached = True
            backend.instance_id = result.instance_id
            backend.ports = dict(result.ports)
            self.bus.write("已有 N.E.K.O 实例就绪，复用该实例（本次不启动前端 dev server）")
            unserved_failure = self._enforce_unserved_dev_bundles(
                config,
                report,
                started_dev_bundles=(),
                reason_prefix="复用已有后端，未启动前端 dev server",
                allow_stale=True,
            )
            if unserved_failure is not None:
                return unserved_failure
            self.state("已就绪", f"复用实例 {report.instance_id[:8]}")
            return PipelineResult(
                ok=True, report=report, backend=backend, dev_servers=[]
            )

        if config.frontend.mode == "dev":
            # Started only now: the backend may have moved the plugin server off its
            # default port, and vite must proxy to the port it actually negotiated.
            # Drop lockfile paths for projects already reinstalled cleanly before the
            # static build so dev startup does not run npm ci a second time.
            dev_changed_paths = [
                p
                for p in paths
                if not any(
                    frontend_mod.node_dependencies_stale((p,), project)
                    for project, installed in self._node_install_results.items() if installed
                )
            ]
            self.state("启动前端 dev server", "热更新模式")
            self.dev_servers = frontend_mod.start_dev_servers(
                config,
                self.bus,
                dry_run=dry_run,
                changed_paths=dev_changed_paths,
                pending=self._state.node_deps_pending,
                prepared_installs=self._node_install_results,
                on_started=self.dev_servers.append,
                on_deps_result=self._record_deps_result,
                plugin_server_port=backend.plugin_server_port(),
                should_stop=lambda: self.cancelled,
            )
            if self.cancelled:
                return self._cancelled_result(report)

            # Check for a migration exit across the health probe as well as before it.
            exited = backend.exited()
            snapshot = None
            if not exited and backend.ports:
                snapshot = backend.healthy()
                if self.cancelled:
                    return self._cancelled_result(report)
                exited = backend.exited()
            if exited:
                drain = getattr(backend, "drain_events", None)
                if callable(drain):
                    drain()
                relaunch = getattr(backend, "relaunch_requested", None)
                if not (backend.exit_code == 0 and callable(relaunch) and relaunch()):
                    # The backend died while dev servers were installing/starting;
                    # do not report ready with a dead backend.
                    report.ready = False
                    self.stop_dev_servers()
                    return self._fail(report, "后端进程提前退出", exit_code=backend.exit_code)
                # A clean storage-migration exit: hand the relaunch to run_once()
                # without claiming this generation ever became ready.
                self.stop_dev_servers()
                report.ready = False
                self.bus.write("后端为存储迁移退出，准备重新拉起 N.E.K.O …")
                self.state("重启后端", "存储位置已变更，正在重新拉起 N.E.K.O …")
                return PipelineResult(
                    ok=True, report=report, backend=backend, dev_servers=[]
                )
            # npm install and the vite wait can take minutes; the backend may have
            # exited or lost a service since wait_until_ready() returned. Only a
            # backend that reported ports can be probed again; readiness without
            # ports means wait_until_ready() had nothing to probe either.
            if snapshot is not None:
                expected = getattr(backend, "instance_id", "") or report.instance_id
                if not snapshot.ready or (expected and snapshot.instance_id != expected):
                    report.ready = False
                    exit_code = backend.exit_code
                    self.stop_all()
                    return self._fail(
                        report,
                        "后端在启动前端 dev server 后失去就绪状态",
                        exit_code=exit_code,
                    )
            self._remind_plugin_mutation_origins(config)
            if not self.dev_servers:
                self.bus.write("没有 dev server 成功启动，前端可能不可用")
                report.frontend_action = "dev-server-failed"
            started_dev_bundles = frontend_mod.bundle_names_for_projects(
                tuple(server.name for server in self.dev_servers)
            )
            unserved_failure = self._enforce_unserved_dev_bundles(
                config,
                report,
                started_dev_bundles=started_dev_bundles,
                reason_prefix="前端 dev server 未能启动",
            )
            if unserved_failure is not None:
                return unserved_failure

        self.state("已就绪", f"实例 {report.instance_id[:8]}")
        self.bus.write(f"启动成功（实例 {report.instance_id[:8] or '?'}）")
        return PipelineResult(
            ok=True, report=report, backend=backend, dev_servers=list(self.dev_servers)
        )
