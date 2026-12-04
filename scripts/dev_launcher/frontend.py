"""Dependency sync and frontend build/dev-server steps."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import DEFAULT_UV_SYNC_TIMEOUT_SECONDS, LauncherConfig
from .logbus import LogBus

#: Files whose changes mean "dependencies may have moved".
DEPENDENCY_FILES = ("pyproject.toml", "uv.lock", "requirements.txt")

#: Frontend sources shipped by the repo's build_frontend script.
FRONTEND_OUTPUTS = (
    "frontend/plugin-manager/dist/index.html",
    "static/react/neko-chat/neko-chat-window.iife.js",
)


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
    return any(not (repo / relative).is_file() for relative in FRONTEND_OUTPUTS)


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


def start_dev_servers(config: LauncherConfig, bus: LogBus, *, dry_run: bool) -> list[subprocess.Popen]:
    """Start one vite dev server per configured frontend project (dev mode)."""
    repo = config.repo.path
    npm = shutil.which("npm")
    if npm is None:
        bus.write("找不到 npm，跳过 dev server")
        return []
    processes: list[subprocess.Popen] = []
    port = config.frontend.dev_port
    for name in config.frontend.dev_servers:
        directory = repo / "frontend" / name
        if not (directory / "package.json").is_file():
            bus.write(f"跳过 dev server：{directory} 不存在")
            continue
        if dry_run:
            bus.write(f"（模拟）在 {name} 启动 npm run dev（端口 {port}）")
            port += 1
            continue
        try:
            process = subprocess.Popen(
                [npm, "run", "dev", "--", "--port", str(port), "--strictPort"],
                cwd=str(directory),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        except OSError as exc:
            bus.write(f"dev server 启动失败（{name}）：{exc}")
            continue
        processes.append(process)
        bus.write(f"dev server 已启动：{name} -> http://localhost:{port}（PID {process.pid}）")
        port += 1
    return processes
