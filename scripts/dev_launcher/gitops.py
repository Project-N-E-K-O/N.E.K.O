"""Git steps: inspect the checkout, then fast-forward it (never merge, never reset)."""

from __future__ import annotations

import dataclasses
import socket
import subprocess
import urllib.parse
from collections.abc import Iterable, Sequence
from pathlib import Path

from .config import LauncherConfig
from .logbus import LogBus


@dataclasses.dataclass(frozen=True)
class GitResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def summary(self) -> str:
        text = (self.stderr or self.stdout).strip()
        return text.splitlines()[-1] if text else f"exit {self.returncode}"


def run_git(
    repo: Path,
    args: Sequence[str],
    *,
    timeout: float,
    extra_config: Sequence[tuple[str, str]] = (),
) -> GitResult:
    """Run git with per-command ``-c`` options only; global config is never touched."""
    command = ["git"]
    for key, value in extra_config:
        command.extend(["-c", f"{key}={value}"])
    command.extend(args)
    try:
        completed = subprocess.run(
            command,
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return GitResult(124, "", f"超时 {timeout:g}s", timed_out=True)
    except OSError as exc:
        return GitResult(127, "", str(exc))
    return GitResult(completed.returncode, completed.stdout, completed.stderr)


def git_output(repo: Path, args: Sequence[str], *, timeout: float = 30.0) -> str:
    result = run_git(repo, args, timeout=timeout)
    return result.stdout.strip() if result.ok else ""


def is_git_checkout(repo: Path) -> bool:
    return repo.is_dir() and bool(git_output(repo, ["rev-parse", "--show-toplevel"]))


def current_branch(repo: Path) -> str:
    return git_output(repo, ["rev-parse", "--abbrev-ref", "HEAD"])


def current_head(repo: Path) -> str:
    return git_output(repo, ["rev-parse", "HEAD"])


def workspace_is_dirty(repo: Path) -> bool:
    result = run_git(repo, ["status", "--porcelain"], timeout=30)
    return bool(result.stdout.strip())


def changed_paths(repo: Path, before: str, after: str) -> list[str]:
    if not before or not after or before == after:
        return []
    result = run_git(repo, ["diff", "--name-only", before, after], timeout=60)
    return [line.strip() for line in result.stdout.splitlines() if line.strip()] if result.ok else []


def proxy_endpoint(proxy: str) -> tuple[str, int] | None:
    try:
        parsed = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
    except ValueError:
        return None
    host = parsed.hostname
    if not host or any(char.isspace() for char in host):
        return None
    return host, parsed.port or (443 if parsed.scheme == "https" else 80)


def probe_tcp(host: str, port: int, *, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def fastgithub_available(config, bus: LogBus) -> bool:
    """True only when an already running FastGithub answers on its proxy port."""
    if not config.enabled:
        return False
    endpoint = proxy_endpoint(config.proxy)
    if endpoint is None:
        bus.write(f"FastGithub 已开启，但代理地址无法解析（{config.proxy}），跳过")
        return False
    host, port = endpoint
    if probe_tcp(host, port, timeout=config.probe_timeout_seconds):
        return True
    bus.write(f"FastGithub 已开启但 {host}:{port} 无响应，跳过该路线")
    return False


@dataclasses.dataclass(frozen=True)
class PullRoute:
    label: str
    args: tuple[str, ...]
    extra_config: tuple[tuple[str, str], ...] = ()


def build_pull_routes(
    branch: str, *, mirrors: Iterable[str], proxy: str | None, remote: str = "origin"
) -> list[PullRoute]:
    routes: list[PullRoute] = []
    if proxy:
        routes.append(
            PullRoute(
                label=f"FastGithub 代理 {proxy}",
                args=("pull", "--ff-only", remote, branch),
                extra_config=(("http.proxy", proxy), ("https.proxy", proxy)),
            )
        )
    for mirror in mirrors:
        routes.append(PullRoute(label=f"镜像 {mirror}", args=("pull", "--ff-only", mirror, branch)))
    routes.append(PullRoute(label=f"直连 {remote}", args=("pull", "--ff-only", remote, branch)))
    return routes


def _diverged(result: GitResult) -> bool:
    text = f"{result.stderr}\n{result.stdout}".lower()
    return "not possible to fast-forward" in text or "diverged" in text


def _rejected(result: GitResult) -> bool:
    text = f"{result.stderr}\n{result.stdout}".lower()
    return "non-fast-forward" in text or "[rejected]" in text


@dataclasses.dataclass
class UpdateOutcome:
    attempted: bool = False
    updated: bool = False
    before: str = ""
    after: str = ""
    route: str = ""
    diverged: bool = False
    stash_message: str = ""


def _stash(repo: Path, bus: LogBus, timeout: float) -> str:
    message = f"dev-launcher auto-stash {__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S}"
    result = run_git(repo, ["stash", "push", "--include-untracked", "-m", message], timeout=timeout)
    if not result.ok:
        raise RuntimeError(f"git stash 失败：{result.summary()}")
    bus.write("已 stash 本地改动")
    return message


def _pop_stash(repo: Path, bus: LogBus, timeout: float) -> bool:
    result = run_git(repo, ["stash", "pop", "--index"], timeout=timeout)
    if result.ok:
        return True
    fallback = run_git(repo, ["stash", "pop"], timeout=timeout)
    if fallback.ok:
        return True
    bus.write(f"stash 恢复失败（改动仍在 git stash 里）：{fallback.summary()}")
    return False


def update_checkout(
    config: LauncherConfig, bus: LogBus, *, dry_run: bool, on_progress=None
) -> UpdateOutcome:
    """Pull fast-forward only. Any failure is reported and startup continues."""
    repo = config.repo.path
    branch = config.repo.branch
    outcome = UpdateOutcome(before=current_head(repo), after=current_head(repo))

    if not config.update.enabled:
        bus.write("配置里关闭了更新，直接使用本地版本")
        return outcome

    if workspace_is_dirty(repo) and config.update.on_dirty == "skip":
        bus.write("本地有未提交改动，本次不更新（on_dirty = skip）")
        return outcome
    if workspace_is_dirty(repo) and not dry_run:
        outcome.stash_message = _stash(repo, bus, config.update.timeout_seconds)
    elif workspace_is_dirty(repo) and dry_run:
        bus.write("（模拟）本地有未提交改动，将先 stash 再拉取")

    proxy = None
    if config.fastgithub.enabled:
        if fastgithub_available(config.fastgithub, bus):
            proxy = config.fastgithub.proxy
            bus.write(f"检测到 FastGithub，代理 {proxy}")
        else:
            bus.write("FastGithub 未运行，改用镜像 / 直连")

    for route in build_pull_routes(
        branch, mirrors=config.update.mirrors, proxy=proxy, remote=config.update.remote
    ):
        outcome.attempted = True
        bus.write(f"拉取尝试：{route.label}")
        if on_progress:
            on_progress(f"拉取更新（{route.label}）")
        if dry_run:
            outcome.route = route.label
            continue
        result = run_git(
            repo,
            route.args,
            timeout=config.update.timeout_seconds,
            extra_config=route.extra_config,
        )
        if result.ok:
            outcome.route = route.label
            break
        if _diverged(result) or _rejected(result):
            outcome.diverged = True
            outcome.route = route.label
            bus.write("分支已分叉，不会自动合并，请手动处理（本次仍用本地版本启动）")
            break
        bus.write(f"该路线失败：{result.summary()}")

    outcome.after = current_head(repo)
    outcome.updated = outcome.after != outcome.before

    if outcome.stash_message and not dry_run:
        bus.write("恢复本地改动")
        if not _pop_stash(repo, bus, config.update.timeout_seconds):
            raise RuntimeError("stash 恢复冲突，已停止。改动仍保存在 `git stash list` 中。")

    if dry_run:
        bus.write(f"（模拟）将使用路线 {outcome.route or '无'}")
    elif outcome.updated:
        bus.write(f"已更新：{outcome.before[:9]} -> {outcome.after[:9]}（{outcome.route}）")
    elif not outcome.diverged:
        bus.write(f"已是最新：{outcome.after[:9]}")
    return outcome
