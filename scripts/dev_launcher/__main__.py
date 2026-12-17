"""CLI entry point: ``python -m scripts.dev_launcher``.

Runs the developer-mode sequence once (update -> dependencies -> frontend ->
start) and stays in front of the backend afterwards. Exit codes:

* ``0`` ready, or nothing was started (``--no-launch`` / ``launch.enabled=false``)
* ``1`` frontend preparation or backend startup failed
* ``2`` configuration or repository problem
* ``130`` interrupted with Ctrl+C
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import signal
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

if __package__ in (None, ""):
    # Allow ``python scripts/dev_launcher/__main__.py`` as well as ``-m``.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "scripts.dev_launcher"

from .config import ConfigError, LauncherConfig, example_toml, load_config
from .errors import diagnostics_report
from .logbus import LogBus
from .pipeline import KIND_REPO, Pipeline, PipelineResult
from .state import repo_scoped_path, state_path

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_NAME = "dev_launcher.toml"


def resolve_config(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    candidate = PACKAGE_ROOT / DEFAULT_CONFIG_NAME
    if candidate.is_file():
        return candidate
    raise ConfigError(
        f"找不到配置 {candidate}。用 --config 指定，或先运行 --init-config 生成一份。"
    )


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def apply_overrides(config: LauncherConfig, args: argparse.Namespace) -> LauncherConfig:
    if args.repo:
        repo = Path(args.repo).expanduser().resolve()
        shared = state_path(config)
        if shared is not None and not _same_path(repo, config.repo.path):
            # Another checkout borrowing this config keeps its own retry record.
            config = dataclasses.replace(config, state_path=repo_scoped_path(shared, repo))
        config = dataclasses.replace(config, repo=dataclasses.replace(config.repo, path=repo))
    if args.branch:
        config = dataclasses.replace(config, repo=dataclasses.replace(config.repo, branch=args.branch))
    if args.no_update:
        config = dataclasses.replace(config, update=dataclasses.replace(config.update, enabled=False))
    if getattr(args, "recover_update", False):
        config = dataclasses.replace(config, recover_update=True)
    if args.no_launch:
        config = dataclasses.replace(config, launch=dataclasses.replace(config.launch, enabled=False))
    if getattr(args, "allow_degraded_frontend", False):
        config = dataclasses.replace(
            config,
            frontend=dataclasses.replace(config.frontend, on_build_failure="warn"),
        )
    return config


def _report_failure(config: LauncherConfig, bus: LogBus, result: PipelineResult) -> int:
    failure = result.failure
    assert failure is not None
    bus.write(f"失败：{failure.reason}")
    if failure.detail:
        bus.write(f"详情：{failure.detail}")
    report = diagnostics_report(
        failure=failure,
        repo=config.repo.path,
        branch=config.repo.branch,
        head=result.report.after or result.report.before,
        config_path=config.config_path,
        log_text=bus.text(120),
        ports=tuple(result.report.ports.values()),
    )
    print("\n" + report + "\n", flush=True)
    # A bad repository path is a usage error, not a startup failure.
    return 2 if result.kind == KIND_REPO else 1


def run_once(config: LauncherConfig, bus: LogBus, *, dry_run: bool) -> int:
    """Run the pipeline; return once the backend is ready (or failed)."""
    pipeline = Pipeline(config, bus)
    try:
        return _run_pipeline(pipeline, config, bus, dry_run=dry_run)
    except KeyboardInterrupt:
        # Applies throughout startup and supervision, including logs and event draining.
        bus.write("收到 Ctrl+C")
        pipeline.stop_all()
        return 130
    except BaseException:
        # An exception at any step must not orphan processes owned by this run.
        pipeline.stop_all()
        raise


def _run_pipeline(pipeline: Pipeline, config: LauncherConfig, bus: LogBus, *, dry_run: bool) -> int:
    result = pipeline.run(dry_run=dry_run)
    if not result.ok:
        pipeline.stop_all()
        return _report_failure(config, bus, result)
    if result.report.frontend_degraded:
        bus.write("警告：前端产物缺失、过期或与模板不一致，当前以降级模式继续（下次启动会重试构建）：")
        for line in result.report.frontend_issues:
            bus.write(f"  - {line}")
    if result.backend is None or result.report.attached:
        # Nothing in this process keeps the dev servers alive, so stop them.
        pipeline.stop_dev_servers()
        return 0
    bus.write("后端在运行，按 Ctrl+C 停止")
    while True:
        assert result.backend.process is not None
        code = result.backend.process.wait()
        drain = getattr(result.backend, "drain_events", None)
        drained = True
        if callable(drain):
            drained = bool(drain())
        relaunch = getattr(result.backend, "relaunch_requested", None)
        if not drained and not (code == 0 and callable(relaunch) and relaunch()):
            # The pipe may still hold the event that explains the exit; a clean
            # exit code alone is not enough to report success.
            bus.write("后端已退出，但输出未读完，无法确认退出原因")
            pipeline.stop_dev_servers()
            return code or 1
        if not (code == 0 and callable(relaunch) and relaunch()):
            pipeline.stop_dev_servers()
            return code or 0
        # The backend exited cleanly for a storage-location migration and delegated
        # spawning the next generation to us (via NEKO_OWNER_RELAUNCH=1).
        result = pipeline.relaunch_backend()
        if not result.ok:
            pipeline.stop_all()
            return _report_failure(config, bus, result)
        if result.backend is None or result.report.attached:
            pipeline.stop_dev_servers()
            return 0
        bus.write("后端已重启，按 Ctrl+C 停止")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.dev_launcher",
        description="同步 N.E.K.O 源码到最新、按需装依赖/构建前端，然后用源码方式启动它。",
    )
    parser.add_argument("--config", help="配置文件路径（默认读仓库根目录的 dev_launcher.toml）")
    parser.add_argument("--repo", help="覆盖 repo.path")
    parser.add_argument("--branch", help="覆盖 repo.branch")
    parser.add_argument("--no-update", action="store_true", help="跳过 git 更新")
    parser.add_argument(
        "--recover-update",
        action="store_true",
        help="更新基准无法找回时跳过 git 更新，重新同步依赖并构建当前检出",
    )
    parser.add_argument("--no-launch", action="store_true", help="只更新，不启动")
    parser.add_argument(
        "--allow-degraded-frontend",
        action="store_true",
        help="前端构建失败且产物缺失/过期/失配时仅告警并降级继续（等价于 frontend.on_build_failure='warn'）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只报告将要做什么，不改任何文件")
    parser.add_argument(
        "--init-config",
        nargs="?",
        const=str(PACKAGE_ROOT / DEFAULT_CONFIG_NAME),
        help="生成一份示例配置后退出",
    )
    return parser


def _raise_interrupt(signum: int, frame: object) -> None:
    """Turn a termination signal into KeyboardInterrupt so the Ctrl+C cleanup runs.

    Closing a terminal delivers SIGHUP twice within a fraction of a millisecond, so
    the first signal makes the handler ignore further ones: the cleanup it starts
    must not be interrupted by the second.
    """
    # Keep this the very first statement: it narrows the window for a second signal.
    for name in ("SIGTERM", "SIGHUP"):
        other = getattr(signal, name, None)
        if other is None:
            continue
        try:
            signal.signal(other, signal.SIG_IGN)
        except (ValueError, OSError):
            pass
    raise KeyboardInterrupt


def install_termination_handlers() -> Callable[[], None]:
    """Route SIGTERM/SIGHUP through the Ctrl+C path on POSIX.

    Returns a callable that restores the previous handlers.
    """
    if sys.platform == "win32":
        return lambda: None
    previous: dict[int, object] = {}
    for name in ("SIGTERM", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        if signal.getsignal(signum) == signal.SIG_IGN:
            # Started under nohup (or similar): keep ignoring this signal.
            continue
        try:
            previous[signum] = signal.signal(signum, _raise_interrupt)
        except (ValueError, OSError):
            # Not the main thread, or the signal cannot be handled here.
            continue

    def restore() -> None:
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler if handler is not None else signal.SIG_DFL)
            except (ValueError, OSError, TypeError):
                pass

    return restore


def main(argv: Sequence[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    args = build_parser().parse_args(argv)

    if args.init_config:
        target = Path(args.init_config).expanduser().resolve()
        if target.exists():
            print(f"{target} 已存在，未覆盖", flush=True)
            return 2
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(example_toml(), encoding="utf-8")
        print(f"已写入示例配置：{target}", flush=True)
        return 0

    try:
        config = apply_overrides(load_config(resolve_config(args.config)), args)
    except ConfigError as exc:
        print(f"配置错误：{exc}", flush=True)
        return 2

    bus = LogBus()
    # Closing the terminal or `kill <pid>` must take the same cleanup path as Ctrl+C.
    restore = install_termination_handlers()
    try:
        return run_once(config, bus, dry_run=args.dry_run)
    except RuntimeError as exc:
        # git/stash failures are reported, not raised as tracebacks.
        bus.write(f"已停止：{exc}")
        return 1
    finally:
        restore()


if __name__ == "__main__":
    raise SystemExit(main())
