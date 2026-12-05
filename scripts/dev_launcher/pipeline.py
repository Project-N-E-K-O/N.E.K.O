"""The one place that knows the order: update, dependencies, frontend, backend."""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable

from . import backend as backend_mod
from . import frontend as frontend_mod
from . import gitops
from .config import LauncherConfig
from .errors import Failure, build_failure
from .logbus import LogBus
from .state import LaunchState, state_path

#: (title, detail) pushed to the window; the window owns everything visual.
StateSink = Callable[[str, str], None]

#: Failure kinds; the CLI maps them to exit codes.
KIND_REPO = "repo"
KIND_STARTUP = "startup"
KIND_CANCELLED = "cancelled"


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
        self._state = state if state is not None else LaunchState.load(state_path(config))
        self._state_file = state_path(config)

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
        self.stop_backend()
        self.stop_dev_servers()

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
        config = self.config
        repo = config.repo.path
        report = RunReport(repo=str(repo))

        if not gitops.is_git_checkout(repo):
            self.bus.write(f"仓库检查失败：{repo} 不是 git 仓库")
            return self._fail(
                report, f"not a git repository: {repo}", kind=KIND_REPO, tail=40
            )

        branch = config.repo.branch
        actual = gitops.current_branch(repo)
        report.before = gitops.current_head(repo)
        self.bus.write(
            f"仓库：{repo}（分支 {branch}，当前 {actual or '?'}，HEAD {report.before[:9]}）"
        )
        if actual and actual not in {"HEAD", branch}:
            self.bus.write(f"注意：当前检出的是 {actual}，不是配置里的 {branch}")

        self.state("同步代码", f"{branch} · {report.before[:9]}")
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
        if self.cancelled:
            self.stop_all()
            return PipelineResult(ok=False, report=report, failure=build_failure("已取消"), kind=KIND_CANCELLED)

        # A failed sync/build from the previous run must be retried even though
        # this run has no new commits to diff against.
        paths = gitops.changed_paths(repo, outcome.before, outcome.after)
        if frontend_mod.needs_dependency_sync(paths) or self._state.deps_pending:
            if self._state.deps_pending and not frontend_mod.needs_dependency_sync(paths):
                self.bus.write("上次依赖同步未完成，本次重试")
            self.state("同步依赖", "检测到 pyproject.toml / uv.lock 变化")
            report.deps_synced = frontend_mod.sync_dependencies(config, self.bus, dry_run=dry_run)
            if not dry_run:
                self._state.deps_pending = not report.deps_synced
                self._save_state()
        elif outcome.updated:
            self.bus.write("依赖文件无变化，跳过 uv sync")

        if config.frontend.mode == "dev":
            report.frontend_action = "dev-server"
            # The backend still serves the packaged frontends, so a fresh checkout
            # (or a previous failed build) needs one build before the dev server.
            if frontend_mod.frontend_outputs_missing(repo) or self._state.frontend_pending:
                self.state("构建前端", "dev 模式缺少产物，先构建一次")
                built = frontend_mod.build_frontend(config, self.bus, dry_run=dry_run)
                if not dry_run:
                    self._state.frontend_pending = not built
                    self._save_state()
                report.frontend_degraded = not built and frontend_mod.frontend_outputs_missing(repo)
                if report.frontend_degraded:
                    self.bus.write("前端产物缺失，页面可能不可用（下次启动会重试构建）")
        else:
            frontend_needed = (
                frontend_mod.frontend_files_changed(paths)
                or frontend_mod.frontend_outputs_missing(repo)
                or self._state.frontend_pending
            )
            if frontend_needed:
                if self._state.frontend_pending and not frontend_mod.frontend_files_changed(paths):
                    self.bus.write("上次前端构建未完成，本次重试")
                report.frontend_action = "build"
                self.state("构建前端", "前端源码有变化")
                built = frontend_mod.build_frontend(config, self.bus, dry_run=dry_run)
                if not dry_run:
                    self._state.frontend_pending = not built
                    self._save_state()
                report.frontend_degraded = not built and frontend_mod.frontend_outputs_missing(repo)
                if report.frontend_degraded:
                    self.bus.write("前端产物缺失，页面可能不可用（下次启动会重试构建）")
            else:
                report.frontend_action = "skipped"
                self.bus.write("前端源码无变化，跳过构建")

        if self.cancelled:
            self.stop_all()
            return PipelineResult(ok=False, report=report, failure=build_failure("已取消"), kind=KIND_CANCELLED)

        if not config.launch.enabled:
            self.bus.write("配置里关闭了启动")
            return PipelineResult(ok=True, report=report, dev_servers=[], kind="")

        backend = backend_mod.Backend(config, self.bus)
        self.backend = backend
        self.state("启动后端", "正在拉起 N.E.K.O …")

        if dry_run:
            self.bus.write(f"（模拟）将启动：{' '.join(config.launch.command)}")
            report.ready = True
            self.state("已就绪", "（模拟）")
            return PipelineResult(ok=True, report=report, dev_servers=list(self.dev_servers))

        snapshot = backend.try_attach()
        if snapshot is not None:
            # Reuse the verified snapshot: probing again could miss a service that
            # exited in between and still report success.
            report.attached = True
            report.ready = snapshot.ready
            report.instance_id = snapshot.instance_id
            report.ports = dict(backend.ports)
            if snapshot.ready:
                self.bus.write("复用已在运行的后端，本次不启动前端 dev server")
                self.state("已就绪", f"复用实例 {snapshot.instance_id[:8]}")
                return PipelineResult(
                    ok=True, report=report, backend=backend, dev_servers=[]
                )
            self.bus.write("复用实例在确认前失联，改为自行启动")

        if config.frontend.mode == "dev":
            self.state("启动前端 dev server", "热更新模式")
            self.dev_servers = frontend_mod.start_dev_servers(
                config,
                self.bus,
                dry_run=dry_run,
                changed_paths=paths,
                pending=self._state.node_deps_pending,
                on_started=self.dev_servers.append,
                on_deps_result=self._record_deps_result,
            )
            if not self.dev_servers and not dry_run:
                self.bus.write("没有 dev server 成功启动，前端可能不可用")
                report.frontend_action = "dev-server-failed"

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
        report.ready = result.ready
        report.instance_id = result.instance_id
        report.ports = dict(result.ports)

        if not result.ready:
            text = result.reason or "启动未完成"
            # The backend we spawned is still alive on timeout; never leave it
            # holding the ports for the next launch.
            self.stop_backend()
            self.stop_dev_servers()
            if self.cancelled:
                return PipelineResult(
                    ok=False,
                    report=report,
                    failure=build_failure("已取消"),
                    kind=KIND_CANCELLED,
                )
            return self._fail(report, text, exit_code=result.exit_code)

        self.state("已就绪", f"实例 {report.instance_id[:8]}")
        self.bus.write(f"启动成功（实例 {report.instance_id[:8] or '?'}）")
        return PipelineResult(
            ok=True, report=report, backend=backend, dev_servers=list(self.dev_servers)
        )
