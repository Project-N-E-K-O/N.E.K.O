"""Dependency sync and frontend build / dev-server steps."""

from __future__ import annotations

import dataclasses
import os
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Sequence
from fnmatch import fnmatchcase
from pathlib import Path

from launcher_core.frontend_bundles import (
    BundleIssue,
    BundleValidationReport,
    bundle_names_for_projects,
    bundle_output_mtimes,
    bundle_outputs_missing,
    find_unrefreshed_stale_bundles,
    format_bundle_issues,
    validate_frontend_bundles,
)
from scripts import tutorial_audio
from scripts.maintain_local import BUILD_OUTPUTS
from utils.frontend_outputs import FRONTEND_BUNDLE_SPECS, FRONTEND_WORKSPACE_INPUTS, FRONTEND_WORKSPACES

from .config import DEFAULT_UV_SYNC_TIMEOUT_SECONDS, LauncherConfig
from .logbus import LogBus
from .workspace import (
    WORKSPACE_ROOT,
    install_project,
    workspace_dependencies_ready,
    workspace_inputs_changed,
    workspace_root,
)

#: Files whose changes mean "dependencies may have moved".
DEPENDENCY_FILES = ("pyproject.toml", "uv.lock", "requirements.txt")

#: Frontend projects that can run a dev server.
NODE_PROJECTS = ("frontend/plugin-manager", "frontend/react-neko-chat")

#: The workspace shares one lockfile across the apps and their local packages.
BUILD_INSTALL_PROJECTS = FRONTEND_WORKSPACES

# Use the same external build inputs as the bundle freshness checks.
_FRONTEND_INPUT_FILES = frozenset(FRONTEND_WORKSPACE_INPUTS).union(
    path for spec in FRONTEND_BUNDLE_SPECS for path in spec.extra_source_files
)
_FRONTEND_INPUT_DIRS = ("frontend/",) + tuple(
    f"{path}/" for spec in FRONTEND_BUNDLE_SPECS for path in spec.extra_source_dirs
)
_FRONTEND_INPUT_GLOBS = tuple(pattern for spec in FRONTEND_BUNDLE_SPECS for pattern in spec.extra_source_globs)

DEV_READY_TIMEOUT_SECONDS = 60.0

#: Read by ``frontend/plugin-manager/vite.config.ts`` as the proxy target.
BACKEND_URL_ENV = "VITE_BACKEND_URL"


def needs_dependency_sync(paths: Sequence[str]) -> bool:
    return any(path in DEPENDENCY_FILES for path in paths)


def frontend_files_changed(paths: Sequence[str]) -> bool:
    for path in paths:
        if path.startswith(_FRONTEND_INPUT_DIRS) or path in _FRONTEND_INPUT_FILES:
            return True
        if any(fnmatchcase(path, pattern) for pattern in _FRONTEND_INPUT_GLOBS):
            return True
        if path in {
            "scripts/unpack_builtin_pngtuber.py",
            "scripts/unpack_builtin_live2d.py",
            "scripts/tutorial_audio.py",
            "assets/tutorial-audio/manifest.json",
        }:
            return True
        if path in {"build_frontend.bat", "build_frontend.sh"}:
            return True
        if path.startswith("assets/") and path.endswith(".tar.gz"):
            # The build scripts unpack Live2D models and tutorial voices into static/.
            return True
    return False


def frontend_outputs_missing(repo: Path) -> bool:
    """True when any required frontend dist artifact is missing or empty."""
    return bundle_outputs_missing(repo)


def check_tutorial_audio(report: BundleValidationReport) -> BundleValidationReport:
    """A manual pull can update voice packs without appearing in the launcher's diff."""
    packs = report.root / "assets/tutorial-audio"
    if report.skipped or not (packs.exists() or (report.root / "scripts/tutorial_audio.py").is_file()):
        return report
    try:
        tutorial_audio.prepare(report.root / "static", packs, check=True)
    except (OSError, ValueError, EOFError, tarfile.TarError, zlib.error) as exc:
        issue = BundleIssue(bundle="tutorial-audio", code="stale_bundle", summary=str(exc))
        return dataclasses.replace(report, issues=(*report.issues, issue))
    return report


def synthetic_missing_outputs_report(repo: Path) -> BundleValidationReport:
    """Fallback report when ``frontend_outputs_missing`` signalled missing dist without file detail."""
    return BundleValidationReport(
        root=repo,
        issues=(
            BundleIssue(
                bundle="frontend",
                code="missing_output",
                summary="One or more required frontend dist outputs are missing or empty",
            ),
        ),
        checked_bundles=(),
        skipped=False,
    )


def sync_dependencies(config: LauncherConfig, bus: LogBus, *, dry_run: bool) -> bool:
    uv = shutil.which("uv")
    if uv is None:
        bus.write("找不到 uv，跳过依赖同步（请手动 uv sync）")
        return False
    if dry_run:
        bus.write("（模拟）依赖文件有变化，将执行 uv sync")
        return True
    bus.write("依赖文件有变化，执行 uv sync …")
    try:
        completed = subprocess.run(
            [uv, "sync"], cwd=str(config.repo.path), timeout=DEFAULT_UV_SYNC_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired:
        bus.write("uv sync 超时，继续使用现有环境")
        return False
    except OSError as exc:
        bus.write(f"uv sync 启动失败：{exc}")
        return False
    if completed.returncode != 0:
        bus.write(f"uv sync 失败（exit {completed.returncode}），继续使用现有环境")
        return False
    bus.write("依赖已同步")
    return True


def _default_build_script(repo: Path) -> Path:
    return repo / ("build_frontend.bat" if sys.platform == "win32" else "build_frontend.sh")


def uses_default_build_script(config: LauncherConfig) -> bool:
    configured = config.frontend.build_script
    repo = config.repo.path
    return not configured or (repo / configured).resolve() == _default_build_script(repo).resolve()


def build_script_for(repo: Path, configured: str | None) -> Path:
    if configured:
        script = (repo / configured).resolve()
        if not script.is_file():
            raise FileNotFoundError(f"找不到前端构建脚本：{script}")
        return script
    script = _default_build_script(repo)
    if not script.is_file():
        raise FileNotFoundError(f"仓库里没有 {script.name}")
    return script


def _kill_build_tree(process: subprocess.Popen, bus: LogBus) -> None:
    """Stop a timed-out or interrupted build, including its npm/vite children."""
    try:
        if sys.platform == "win32":
            terminate_process_tree(process)
        else:
            # The wrapper may already have exited, but its group can still exist.
            os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except (OSError, subprocess.TimeoutExpired) as exc:
        bus.write(f"无法清理前端构建进程树：{exc}")
    try:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        bus.write(f"无法停止前端构建进程：{exc}")


def build_frontend(
    config: LauncherConfig, bus: LogBus, *, dry_run: bool, workspace_prepared: bool = False
) -> bool:
    repo = config.repo.path
    try:
        script = build_script_for(repo, config.frontend.build_script)
    except FileNotFoundError as exc:
        bus.write(f"跳过前端构建：{exc}")
        return False
    if dry_run:
        bus.write(f"（模拟）将执行 {script.name}")
        return True
    bus.write(f"前端源码有变化，执行 {script.name} …")
    before_output_mtimes = bundle_output_mtimes(repo)
    command = [str(script)] if sys.platform != "win32" else ["cmd", "/c", str(script)]
    if workspace_prepared and uses_default_build_script(config):
        # A process-local argument avoids sticky environment variables that
        # could otherwise disable installation on a later manual build.
        command.append("--deps-ready")
    process_options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    try:
        process = subprocess.Popen(command, cwd=str(repo), **process_options)
    except OSError as exc:
        bus.write(f"前端构建无法启动：{exc}")
        return False
    try:
        exit_code = process.wait(timeout=config.frontend.build_timeout_seconds)
    except subprocess.TimeoutExpired:
        _kill_build_tree(process, bus)
        bus.write("前端构建超时，将校验现有前端产物状态")
        return False
    except BaseException:
        _kill_build_tree(process, bus)
        raise
    if exit_code != 0:
        bus.write(f"前端构建失败（exit {exit_code}），将校验现有前端产物状态")
        return False
    # Verify required dist outputs and template/manifest contracts across every
    # bundle (without Vite dev-server exemption) before declaring a full build
    # complete and clearing pending build flags.
    validation = validate_frontend_bundles(
        repo,
        check_missing=True,
        check_freshness=False,
        check_templates=True,
    )
    unrefreshed_issues, freshness_warnings = find_unrefreshed_stale_bundles(
        repo,
        before_output_mtimes=before_output_mtimes,
    )
    for warning in freshness_warnings:
        bus.write(f"提示：{warning}")
    validation = check_tutorial_audio(validation)
    combined_issues = (*validation.issues, *unrefreshed_issues)
    if combined_issues:
        combined_report = BundleValidationReport(
            root=validation.root,
            issues=combined_issues,
            checked_bundles=validation.checked_bundles,
            skipped=False,
        )
        bus.write("前端构建脚本已退出，但产物校验未通过：")
        for line in format_bundle_issues(combined_report):
            bus.write(f"  - {line}")
        return False
    bus.write("前端构建完成")
    return True


# --------------------------------------------------------------------------- #
# Dev servers
# --------------------------------------------------------------------------- #


#: Per-project files whose change means ``node_modules`` may be stale.
NODE_DEPENDENCY_FILES = ("package.json", "package-lock.json")


def node_install_needed(directory: Path, *, reinstall: bool = False) -> bool:
    """True when ``ensure_node_dependencies`` would run npm for this project."""
    if reinstall:
        return True
    root = workspace_root(directory)
    if root is not None:
        return not workspace_dependencies_ready(root)
    return not (directory / "node_modules").is_dir()


def ensure_node_dependencies(
    directory: Path, bus: LogBus, *, timeout: float, reinstall: bool = False
) -> bool:
    """Install with the lockfile when needed; skip a complete, up-to-date tree."""
    if not node_install_needed(directory, reinstall=reinstall):
        return True
    root = workspace_root(directory)
    if root is not None:
        directory = root
        for filename in NODE_DEPENDENCY_FILES:
            if not (root / filename).is_file():
                bus.write(f"仓库根目录缺少 {filename}，无法执行 npm ci")
                return False
    npm = shutil.which("npm")
    if npm is None:
        bus.write(f"找不到 npm，无法为 {directory.name} 安装前端依赖")
        return False
    command = [npm, "ci"] if root is not None or (directory / "package-lock.json").is_file() else [npm, "install"]
    bus.write(f"{directory.name} 需要安装前端依赖，执行 {' '.join(command)} …")
    try:
        completed = subprocess.run(
            command,
            cwd=str(directory),
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        bus.write(f"{directory.name} 前端依赖安装失败：{exc}")
        return False
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-3:]
        bus.write(f"{directory.name} 前端依赖安装失败（exit {completed.returncode}）：{' / '.join(tail)}")
        return False
    if root is not None and not workspace_dependencies_ready(root):
        bus.write("npm ci 完成后，工作区依赖仍有缺失或与根锁文件不一致，无法继续构建")
        return False
    bus.write(f"{directory.name} 前端依赖已安装")
    return True


def project_directory(repo: Path, name: str) -> Path:
    """Accept both ``plugin-manager`` and ``frontend/plugin-manager``."""
    if name == WORKSPACE_ROOT:
        return repo
    return repo / name if "/" in name else repo / "frontend" / name


def node_dependencies_stale(paths: Sequence[str], project_relative: str) -> bool:
    """True when this project's ``package.json`` / lockfile changed in the update."""
    if project_relative == WORKSPACE_ROOT:
        return workspace_inputs_changed(paths)
    prefix = project_relative.rstrip("/")
    return any(path in {f"{prefix}/{name}" for name in NODE_DEPENDENCY_FILES} for path in paths)


def dev_server_projects(repo: Path, names: Sequence[str]) -> tuple[str, ...]:
    """Relative paths of the configured dev-server projects that really exist."""
    projects: list[str] = []
    for name in names:
        directory = project_directory(repo, name)
        if not (directory / "package.json").is_file():
            continue
        projects.append(directory.relative_to(repo).as_posix())
    return tuple(projects)


def excluded_dev_bundles(config: LauncherConfig) -> tuple[str, ...]:
    """Bundle names currently served live by Vite dev servers in ``dev`` mode."""
    if config.frontend.mode != "dev":
        return ()
    served = dev_server_projects(config.repo.path, config.frontend.dev_servers)
    return bundle_names_for_projects(served)


def static_frontend_changed(paths: Sequence[str], dev_projects: Sequence[str]) -> bool:
    """True when a frontend change lands outside every project that runs a dev server.

    Those projects are rebuilt by vite while the launcher runs, so their edits need no
    build. Everything else (the packaged chat window, the PNGtuber unpack, the build
    scripts themselves) is only refreshed by ``build_frontend``: the backend keeps
    serving the old files until one runs.
    """
    prefixes = tuple(f"{project.rstrip('/')}/" for project in dev_projects)
    for path in paths:
        if not frontend_files_changed((path,)):
            continue
        if any(path.startswith(prefix) for prefix in prefixes):
            continue
        return True
    return False


@dataclasses.dataclass
class DevServer:
    name: str
    port: int
    process: subprocess.Popen
    output: deque[str]

    def tail(self, count: int = 8) -> str:
        return " / ".join(list(self.output)[-count:])


_LOOPBACK_HOSTS = ("127.0.0.1", "::1")


def _port_open(port: int, timeout: float = 0.4) -> bool:
    """True when something accepts connections on this port, over IPv4 or IPv6 loopback.

    vite listens on ``localhost``, which may resolve to ``::1`` only (common on macOS),
    so probing 127.0.0.1 alone would report a healthy dev server as down.
    """
    for host in _LOOPBACK_HOSTS:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def _pipe(process: subprocess.Popen, output: deque[str]) -> None:
    assert process.stdout is not None
    try:
        for line in iter(process.stdout.readline, ""):
            if not line:
                break
            text = line.rstrip("\n")
            output.append(text)
            while len(output) > 200:
                output.popleft()
    finally:
        try:
            process.stdout.close()
        except OSError:
            pass


def terminate_process_tree(process: subprocess.Popen, *, timeout: float = 15.0) -> None:
    """Kill the dev server and everything it spawned.

    ``npm run`` executes the script through a shell, so the process we track is the npm
    wrapper and the listener is a grandchild. ``start_dev_servers`` gives each server its
    own session on POSIX, which lets the whole group be signalled here; on Windows
    ``taskkill /T`` walks the tree instead.
    """
    if sys.platform == "win32":
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                timeout=timeout,
            )
        return
    # Signal the group even when the wrapper already exited: the server it started may
    # still be listening, and a missing group simply raises ProcessLookupError.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError:
        process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            process.kill()
        process.wait()


def start_dev_servers(
    config: LauncherConfig,
    bus: LogBus,
    *,
    dry_run: bool,
    changed_paths: Sequence[str] = (),
    pending: dict[str, bool] | None = None,
    prepared_installs: dict[str, bool] | None = None,
    on_started: Callable[[DevServer], None] | None = None,
    on_deps_result: Callable[[str, bool], None] | None = None,
    plugin_server_port: int | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> list[DevServer]:
    """Start one vite dev server per configured project and wait until it listens.

    ``on_started`` runs as soon as each server is ready, so an interruption while a
    later project is still starting can still stop the earlier ones. ``on_deps_result``
    reports every install attempt so the caller can persist a retry flag.
    ``plugin_server_port`` is the port the backend negotiated for the plugin server;
    vite proxies to the fixed default otherwise, which is wrong after a fallback.
    """
    repo = config.repo.path
    npm = shutil.which("npm")
    if npm is None:
        bus.write("找不到 npm，跳过 dev server")
        return []
    env: dict[str, str] | None = None
    if plugin_server_port and not os.environ.get(BACKEND_URL_ENV):
        # An explicit VITE_BACKEND_URL from the user still wins.
        env = {**os.environ, BACKEND_URL_ENV: f"http://localhost:{plugin_server_port}"}
    servers: list[DevServer] = []
    pending_flags = pending if pending is not None else {}
    # All workspace servers share a single install result, including failure.
    # Never replace node_modules under a running sibling dev server.
    install_results = dict(prepared_installs or {})
    port = config.frontend.dev_port
    for name in config.frontend.dev_servers:
        if should_stop is not None and should_stop():
            break
        directory = project_directory(repo, name)
        relative = directory.relative_to(repo).as_posix()
        if not (directory / "package.json").is_file():
            bus.write(f"跳过 dev server：{directory} 不存在")
            continue
        if dry_run:
            bus.write(f"（模拟）在 {directory.name} 启动 npm run dev（端口 {port}）")
            port += 1
            continue
        if _port_open(port):
            # Something else already listens there. Accepting it as our own server would
            # report success while vite dies on EADDRINUSE, and no later step watches it.
            bus.write(
                f"dev server 跳过（{directory.name}）：端口 {port} 已被占用"
                "（可能是上次残留的 dev server，先结束它再启动）"
            )
            port += 1
            continue
        project = install_project(repo, relative)
        install_dir = project_directory(repo, project)
        if project not in install_results:
            reinstall = node_dependencies_stale(changed_paths, project) or bool(pending_flags.get(project))
            if node_install_needed(install_dir, reinstall=reinstall):
                # npm ci replaces the tree, so persist the retry before it can
                # leave a partial installation after a cancellation.
                pending_flags[project] = True
                if on_deps_result is not None:
                    on_deps_result(project, False)
            if should_stop is not None and should_stop():
                break
            installed = ensure_node_dependencies(
                install_dir, bus, timeout=config.frontend.build_timeout_seconds, reinstall=reinstall
            )
            install_results[project] = installed
            if installed:
                pending_flags.pop(project, None)
            else:
                pending_flags[project] = True
            if on_deps_result is not None:
                on_deps_result(project, installed)
        if should_stop is not None and should_stop():
            break
        if not install_results[project]:
            port += 1
            continue
        workspace_args = [f"--workspace={relative}"] if project == WORKSPACE_ROOT else []
        popen_kwargs: dict[str, object] = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            # Own session, so terminate_process_tree can signal the whole group: npm runs
            # the script through a shell, and the listener is that shell's child.
            popen_kwargs["start_new_session"] = True
        try:
            process = subprocess.Popen(
                [npm, "run", "dev", *workspace_args, "--", "--port", str(port), "--strictPort"],
                cwd=str(install_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                **popen_kwargs,
            )
        except OSError as exc:
            bus.write(f"dev server 启动失败（{directory.name}）：{exc}")
            port += 1
            continue
        output: deque[str] = deque(maxlen=200)
        try:
            # The process belongs to us from here on: a failure while the output thread
            # starts, or Ctrl+C, must stop it rather than leave it holding the port.
            threading.Thread(target=_pipe, args=(process, output), daemon=True).start()

            deadline = time.monotonic() + config.frontend.dev_start_timeout_seconds
            while time.monotonic() < deadline:
                if should_stop is not None and should_stop():
                    break
                if _port_open(port):
                    break
                if process.poll() is not None:
                    break
                time.sleep(0.3)

            if should_stop is not None and should_stop():
                terminate_process_tree(process)
                break
            if process.poll() is not None or not _port_open(port):
                reason = (
                    f"进程退出（exit {process.returncode}）"
                    if process.poll() is not None
                    else "端口未监听"
                )
                bus.write(f"dev server 未就绪（{directory.name}，{reason}）：{' / '.join(list(output)[-3:])}")
                terminate_process_tree(process)
                port += 1
                continue
        except BaseException:
            # Ctrl+C (or any failure) while this server was starting: do not leak it.
            terminate_process_tree(process)
            raise

        server = DevServer(name=directory.name, port=port, process=process, output=output)
        servers.append(server)
        if on_started is not None:
            on_started(server)
        bus.write(f"dev server 已启动：{directory.name} -> http://localhost:{port}（PID {process.pid}）")
        port += 1
    return servers


def stop_dev_servers(servers: Sequence[DevServer], bus: LogBus | None = None) -> None:
    for server in servers:
        # Never skip a server whose npm wrapper already exited: on POSIX the session it
        # led can still be listening, and only the group signal reaches it.
        if server.process.poll() is not None and sys.platform == "win32":
            continue
        terminate_process_tree(server.process)
        if bus is not None:
            bus.write(f"已停止 dev server：{server.name}")
