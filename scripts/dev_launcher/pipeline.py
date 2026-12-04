"""The one place that knows the order: update, dependencies, frontend, backend."""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable
from pathlib import Path

from . import backend as backend_mod
from . import frontend as frontend_mod
from . import gitops
from .config import LauncherConfig
from .errors import Failure, build_failure
from .logbus import LogBus

#: (title, detail) pushed to the window; the window owns everything visual.
StateSink = Callable[[str, str], None]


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


class Pipeline:
    """Runs the startup sequence once. The UI may run it on a worker thread."""

    def __init__(
        self,
        config: LauncherConfig,
        bus: LogBus,
        *,
        on_state: StateSink | None = None,
    ) -> None:
        self.config = config
        self.bus = bus
        self._on_state = on_state
        self._cancel = threading.Event()
        self.backend: backend_mod.Backend | None = None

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

    def run(self, *, dry_run: bool = False) -> PipelineResult:
        config = self.config
        repo = config.repo.path
        report = RunReport(repo=str(repo))

        if not gitops.is_git_checkout(repo):
            failure = build_failure(
                f"not a git repository: {repo}", log_tail=tuple(self.bus.tail(40))
            )
            self.bus.write(f"仓库检查失败：{repo} 不是 git 仓库")
            return PipelineResult(ok=False, report=report, failure=failure)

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
            return PipelineResult(ok=False, report=report, failure=build_failure("已取消"))

        paths = gitops.changed_paths(repo, outcome.before, outcome.after)
        if frontend_mod.needs_dependency_sync(paths):
            self.state("同步依赖", "检测到 pyproject.toml / uv.lock 变化")
            report.deps_synced = frontend_mod.sync_dependencies(config, self.bus, dry_run=dry_run)
        elif outcome.updated:
            self.bus.write("依赖文件无变化，跳过 uv sync")

        frontend_changed = frontend_mod.frontend_files_changed(paths) or frontend_mod.frontend_outputs_missing(repo)
        if config.frontend.mode == "dev":
            report.frontend_action = "dev-server"
            self.state("启动前端 dev server", "热更新模式")
            frontend_mod.start_dev_servers(config, self.bus, dry_run=dry_run)
        elif frontend_changed:
            report.frontend_action = "build"
            self.state("构建前端", "前端源码有变化")
            frontend_mod.build_frontend(config, self.bus, dry_run=dry_run)
        else:
            report.frontend_action = "skipped"
            self.bus.write("前端源码无变化，跳过构建")

        if self.cancelled:
            return PipelineResult(ok=False, report=report, failure=build_failure("已取消"))

        if not config.launch.enabled:
            self.bus.write("配置里关闭了启动")
            return PipelineResult(ok=True, report=report)

        backend = backend_mod.Backend(config, self.bus)
        self.backend = backend
        self.state("启动后端", "正在拉起 N.E.K.O …")

        if backend.try_attach():
            report.attached = True
            snapshot = backend.healthy()
            report.ready = snapshot.ready
            report.instance_id = snapshot.instance_id
            report.ports = dict(backend.ports)
            self.state("已就绪", f"复用实例 {snapshot.instance_id[:8]}")
            return PipelineResult(ok=True, report=report, backend=backend)

        if dry_run:
            self.bus.write(f"（模拟）将启动：{' '.join(config.launch.command)}")
            report.ready = True
            self.state("已就绪", "（模拟）")
            return PipelineResult(ok=True, report=report)

        try:
            backend.spawn()
        except OSError as exc:
            failure = build_failure(
                f"{exc}", log_tail=tuple(self.bus.tail(40))
            )
            self.bus.write(f"启动失败：{exc}")
            return PipelineResult(ok=False, report=report, failure=failure)

        self.state("等待就绪", "等待后端启动完成")
        result = backend_mod.wait_until_ready(
            backend,
            config,
            on_progress=lambda text: self.state("等待就绪", text),
            should_stop=lambda: self.cancelled,
        )
        report.ready = result.ready
        report.instance_id = result.instance_id
        report.ports = dict(result.ports)

        if not result.ready:
            text = result.reason or "启动未完成"
            failure = build_failure(
                text,
                exit_code=result.exit_code,
                log_tail=tuple(self.bus.tail(60)),
            )
            self.bus.write(f"启动失败：{text}")
            return PipelineResult(ok=False, report=report, failure=failure, backend=backend)

        self.state("已就绪", f"实例 {report.instance_id[:8]}")
        self.bus.write(f"启动成功（实例 {report.instance_id[:8] or '?'}）")
        return PipelineResult(ok=True, report=report, backend=backend)


def read_head(repo: Path) -> str:
    return gitops.current_head(repo)
