"""Dependency sync and frontend build / dev-server steps."""

from __future__ import annotations

import dataclasses
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Sequence
from pathlib import Path

from scripts.maintain_local import BUILD_OUTPUTS

from .config import DEFAULT_UV_SYNC_TIMEOUT_SECONDS, LauncherConfig
from .logbus import LogBus

#: Files whose changes mean "dependencies may have moved".
DEPENDENCY_FILES = ("pyproject.toml", "uv.lock", "requirements.txt")

#: Frontend projects that can run a dev server.
NODE_PROJECTS = ("frontend/plugin-manager", "frontend/react-neko-chat")

DEV_READY_TIMEOUT_SECONDS = 60.0


def needs_dependency_sync(paths: Sequence[str]) -> bool:
    return any(path in DEPENDENCY_FILES for path in paths)


def frontend_files_changed(paths: Sequence[str]) -> bool:
    for path in paths:
        if path.startswith("frontend/"):
            return True
        if path.startswith("scripts/unpack_builtin_pngtuber.py"):
            return True
        if path in {"build_frontend.bat", "build_frontend.sh"}:
            return True
    return False


def frontend_outputs_missing(repo: Path) -> bool:
    """True when one of ``maintain_local.BUILD_OUTPUTS`` is absent or empty."""
    for relative in BUILD_OUTPUTS:
        path = repo / relative
        if not path.exists():
            return True
        if path.is_dir() and not any(path.iterdir()):
            return True
    return False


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


def build_script_for(repo: Path, configured: str | None) -> Path:
    if configured:
        script = (repo / configured).resolve()
        if not script.is_file():
            raise FileNotFoundError(f"找不到前端构建脚本：{script}")
        return script
    name = "build_frontend.bat" if sys.platform == "win32" else "build_frontend.sh"
    script = repo / name
    if not script.is_file():
        raise FileNotFoundError(f"仓库里没有 {name}")
    return script


def build_frontend(config: LauncherConfig, bus: LogBus, *, dry_run: bool) -> bool:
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
    command = [str(script)] if sys.platform != "win32" else ["cmd", "/c", str(script)]
    try:
        completed = subprocess.run(
            command, cwd=str(repo), timeout=config.frontend.build_timeout_seconds
        )
    except subprocess.TimeoutExpired:
        bus.write("前端构建超时，继续用现有产物启动")
        return False
    except OSError as exc:
        bus.write(f"前端构建无法启动：{exc}")
        return False
    if completed.returncode != 0:
        bus.write(f"前端构建失败（exit {completed.returncode}），继续用现有产物启动")
        return False
    bus.write("前端构建完成")
    return True


# --------------------------------------------------------------------------- #
# Dev servers
# --------------------------------------------------------------------------- #


def ensure_node_dependencies(directory: Path, bus: LogBus, *, timeout: float) -> bool:
    """Install with the lockfile when ``node_modules`` is absent; skip otherwise."""
    if (directory / "node_modules").is_dir():
        return True
    npm = shutil.which("npm")
    if npm is None:
        bus.write(f"找不到 npm，无法为 {directory.name} 安装前端依赖")
        return False
    command = [npm, "ci"] if (directory / "package-lock.json").is_file() else [npm, "install"]
    bus.write(f"{directory.name} 缺少 node_modules，执行 {' '.join(command)} …")
    try:
        completed = subprocess.run(
            command, cwd=str(directory), timeout=timeout, capture_output=True, text=True, encoding="utf-8"
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        bus.write(f"{directory.name} 前端依赖安装失败：{exc}")
        return False
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-3:]
        bus.write(f"{directory.name} 前端依赖安装失败（exit {completed.returncode}）：{' / '.join(tail)}")
        return False
    bus.write(f"{directory.name} 前端依赖已安装")
    return True


@dataclasses.dataclass
class DevServer:
    name: str
    port: int
    process: subprocess.Popen
    output: deque[str]

    def tail(self, count: int = 8) -> str:
        return " / ".join(list(self.output)[-count:])


def _port_open(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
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
    """Kill the dev server and everything it spawned."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, timeout=timeout
        )
        return
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def start_dev_servers(config: LauncherConfig, bus: LogBus, *, dry_run: bool) -> list[DevServer]:
    """Start one vite dev server per configured project and wait until it listens."""
    repo = config.repo.path
    npm = shutil.which("npm")
    if npm is None:
        bus.write("找不到 npm，跳过 dev server")
        return []
    servers: list[DevServer] = []
    port = config.frontend.dev_port
    for name in config.frontend.dev_servers:
        directory = repo / name if "/" in name else repo / "frontend" / name
        if not (directory / "package.json").is_file():
            bus.write(f"跳过 dev server：{directory} 不存在")
            continue
        if dry_run:
            bus.write(f"（模拟）在 {directory.name} 启动 npm run dev（端口 {port}）")
            port += 1
            continue
        if not ensure_node_dependencies(directory, bus, timeout=config.frontend.build_timeout_seconds):
            continue
        try:
            process = subprocess.Popen(
                [npm, "run", "dev", "--", "--port", str(port), "--strictPort"],
                cwd=str(directory),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        except OSError as exc:
            bus.write(f"dev server 启动失败（{directory.name}）：{exc}")
            port += 1
            continue
        output: deque[str] = deque(maxlen=200)
        threading.Thread(target=_pipe, args=(process, output), daemon=True).start()

        deadline = time.monotonic() + config.frontend.dev_start_timeout_seconds
        while time.monotonic() < deadline:
            if _port_open(port):
                break
            if process.poll() is not None:
                break
            time.sleep(0.3)

        if process.poll() is not None or not _port_open(port):
            reason = f"进程退出（exit {process.returncode}）" if process.poll() is not None else "端口未监听"
            bus.write(f"dev server 未就绪（{directory.name}，{reason}）：{' / '.join(list(output)[-3:])}")
            terminate_process_tree(process)
            port += 1
            continue

        servers.append(DevServer(name=directory.name, port=port, process=process, output=output))
        bus.write(f"dev server 已启动：{directory.name} -> http://localhost:{port}（PID {process.pid}）")
        port += 1
    return servers


def stop_dev_servers(servers: Sequence[DevServer], bus: LogBus | None = None) -> None:
    for server in servers:
        if server.process.poll() is not None:
            continue
        terminate_process_tree(server.process)
        if bus is not None:
            bus.write(f"已停止 dev server：{server.name}")
