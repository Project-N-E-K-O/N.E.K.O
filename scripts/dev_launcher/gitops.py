"""Git steps: inspect the checkout, then fast-forward it (never merge, never reset).

The update is deliberately narrow: only the configured branch is fast-forwarded,
only when the tree is clean, and only when ``origin`` is the official repository.
Local integration branches belong to ``scripts/maintain_local.py``.
"""

from __future__ import annotations

import dataclasses
import os
import socket
import subprocess
import urllib.parse
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from scripts.maintain_local import official_required

from .config import LauncherConfig
from .errors import redact_url_credentials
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
    env: Mapping[str, str] | None = None,
) -> GitResult:
    """Run git with per-command options; global config is never touched."""
    command = ["git"]
    for key, value in extra_config:
        command.extend(["-c", f"{key}={value}"])
    command.extend(args)
    try:
        completed = subprocess.run(
            command,
            cwd=str(repo),
            capture_output=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return GitResult(124, "", f"超时 {timeout:g}s", timed_out=True)
    except OSError as exc:
        return GitResult(127, "", str(exc))
    return GitResult(
        completed.returncode,
        completed.stdout.decode("utf-8", errors="replace"),
        completed.stderr.decode("utf-8", errors="replace"),
    )


def git_output(repo: Path, args: Sequence[str], *, timeout: float = 30.0) -> str:
    result = run_git(repo, args, timeout=timeout)
    return result.stdout.strip() if result.ok else ""


def is_git_checkout(repo: Path) -> bool:
    return repo.is_dir() and bool(git_output(repo, ["rev-parse", "--show-toplevel"]))


def current_branch(repo: Path) -> str:
    return git_output(repo, ["rev-parse", "--abbrev-ref", "HEAD"])


def current_head(repo: Path) -> str:
    return git_output(repo, ["rev-parse", "HEAD"])


class GitInspectionError(RuntimeError):
    """Git could not verify the worktree or compute the update diff."""


def workspace_is_dirty(repo: Path) -> bool:
    result = run_git(repo, ["--no-optional-locks", "status", "--porcelain", "--untracked-files=all"], timeout=30)
    if not result.ok:
        raise GitInspectionError(f"git status: {result.summary()}")
    return bool(result.stdout)


def changed_paths(repo: Path, before: str, after: str) -> list[str]:
    if not before or not after:
        raise GitInspectionError("无法确定 Git 更新前后的版本")
    if before == after:
        return []
    # NUL preserves non-ASCII/whitespace; treating renames as delete + add
    # lets the planner see paths that moved out of a watched directory.
    result = run_git(
        repo,
        ["diff", "--name-only", "-z", "--no-renames", "--end-of-options", before, after, "--"],
        timeout=60,
    )
    if not result.ok:
        raise GitInspectionError(f"git diff: {result.summary()}")
    return result.stdout.removesuffix("\0").split("\0") if result.stdout else []


def official_origin_problem(repo: Path) -> str | None:
    """Return why ``origin`` is not the official repository, or None when it is."""
    try:
        official_required(repo)
    except (ValueError, subprocess.CalledProcessError, OSError) as exc:
        return str(exc)
    return None


def proxy_endpoint(proxy: str) -> tuple[str, int] | None:
    try:
        parsed = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        host = parsed.hostname
        if not host or any(char.isspace() for char in host):
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        # ``parsed.port`` raises for a non-numeric or out-of-range port.
        return None
    if not 0 < port < 65536:
        return None
    return host, port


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
        bus.write("FastGithub 已开启，但代理地址无法解析，跳过")
        return False
    host, port = endpoint
    if probe_tcp(host, port, timeout=config.probe_timeout_seconds):
        return True
    bus.write(f"FastGithub 已开启但 {host}:{port} 无响应，跳过该路线")
    return False


@dataclasses.dataclass(frozen=True)
class PullRoute:
    """One fetch + fast-forward merge pair."""

    label: str
    fetch_source: str
    fetch_refspec: str
    merge_ref: str
    extra_config: tuple[tuple[str, str], ...] = ()
    is_mirror: bool = False


def build_pull_routes(
    branch: str, *, mirrors: Iterable[str], proxy: str | None, remote: str = "origin"
) -> list[PullRoute]:
    """FastGithub proxy -> configured mirrors -> direct, in that order."""
    official_ref = f"refs/remotes/{remote}/{branch}"
    official_refspec = f"+refs/heads/{branch}:{official_ref}"
    routes: list[PullRoute] = []
    if proxy:
        routes.append(
            PullRoute(
                label=f"FastGithub 代理 {redact_url_credentials(proxy, bare_proxy=True)}",
                fetch_source=remote,
                fetch_refspec=official_refspec,
                merge_ref=official_ref,
                extra_config=(("http.proxy", proxy), ("https.proxy", proxy)),
            )
        )
    for mirror in mirrors:
        routes.append(
            PullRoute(
                label=f"镜像 {redact_url_credentials(mirror)}",
                fetch_source=mirror,
                fetch_refspec=f"+refs/heads/{branch}:refs/dev-launcher/mirror-{branch}",
                merge_ref=f"refs/dev-launcher/mirror-{branch}",
                is_mirror=True,
            )
        )
    routes.append(
        PullRoute(
            label=f"直连 {remote}",
            fetch_source=remote,
            fetch_refspec=official_refspec,
            merge_ref=official_ref,
        )
    )
    return routes


def _diverged(result: GitResult) -> bool:
    text = f"{result.stderr}\n{result.stdout}".lower()
    return "not possible to fast-forward" in text or "diverged" in text


@dataclasses.dataclass
class UpdateOutcome:
    attempted: bool = False
    updated: bool = False
    before: str = ""
    after: str = ""
    route: str = ""
    diverged: bool = False
    skipped: str = ""


def update_checkout(
    config: LauncherConfig, bus: LogBus, *, dry_run: bool, on_progress=None
) -> UpdateOutcome:
    """Fast-forward the configured branch. Any failure is reported and startup continues."""
    repo = config.repo.path
    branch = config.repo.branch
    head = current_head(repo)
    outcome = UpdateOutcome(before=head, after=head)
    if not head:
        bus.write("无法确认当前 HEAD，本次不更新")
        outcome.skipped = "head"
        return outcome

    if not config.update.enabled:
        bus.write("配置里关闭了更新，直接使用本地版本")
        outcome.skipped = "disabled"
        return outcome

    current = current_branch(repo)
    if current in {"", "HEAD"}:
        bus.write("当前是 detached HEAD，跳过自动更新")
        outcome.skipped = "detached"
        return outcome
    if current != branch:
        if current.startswith("local/"):
            bus.write(
                f"当前在本地集成分支 {current}，跳过自动更新；"
                "如需跟进主线，请用 scripts/maintain_local.py 的 fetch / review / merge"
            )
        else:
            bus.write(f"当前分支 {current} 不是配置的 {branch}，跳过自动更新")
        outcome.skipped = "branch"
        return outcome

    try:
        dirty = workspace_is_dirty(repo)
    except GitInspectionError as exc:
        bus.write(f"无法确认工作区干净，本次不更新：{exc}")
        outcome.skipped = "status"
        return outcome
    if dirty:
        bus.write("本地有未提交改动，本次不更新；请先提交，或用 scripts/maintain_local.py 合并主线")
        outcome.skipped = "dirty"
        return outcome

    problem = official_origin_problem(repo)
    if problem is not None:
        bus.write(f"origin 不是官方仓库，跳过自动更新：{problem.splitlines()[0]}")
        outcome.skipped = "origin"
        return outcome

    proxy = None
    if config.fastgithub.enabled:
        if fastgithub_available(config.fastgithub, bus):
            proxy = config.fastgithub.proxy
            bus.write(f"检测到 FastGithub，代理 {redact_url_credentials(proxy, bare_proxy=True)}")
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
        fetched = run_git(
            repo,
            ["fetch", route.fetch_source, route.fetch_refspec],
            timeout=config.update.timeout_seconds,
            extra_config=route.extra_config,
        )
        if not fetched.ok:
            summary = fetched.summary()
            if route.extra_config and proxy:
                # Git may echo the literal configuration, including a bare proxy
                # login that is ambiguous outside this context.
                summary = summary.replace(proxy, redact_url_credentials(proxy, bare_proxy=True))
            bus.write(f"该路线失败：{summary}")
            continue
        # Divergence is classified from Git's diagnostic, not its generic exit code.
        # Keep that diagnostic stable without changing the user's own Git settings.
        merged = run_git(
            repo,
            ["merge", "--ff-only", route.merge_ref],
            timeout=config.update.timeout_seconds,
            env={**os.environ, "LC_ALL": "C", "LANGUAGE": "C"},
        )
        if merged.ok:
            outcome.route = route.label
            break
        if _diverged(merged):
            if route.is_mirror:
                bus.write("该镜像与本地分支分叉，尝试下一条路线")
                continue
            outcome.diverged = True
            outcome.route = route.label
            bus.write("分支已分叉，不会自动合并，请手动处理（本次仍用本地版本启动）")
            break
        bus.write(f"合并失败：{merged.summary()}")

    outcome.after = current_head(repo)
    outcome.updated = outcome.after != outcome.before

    if dry_run:
        bus.write(f"（模拟）将使用路线 {outcome.route or '无'}")
    elif outcome.updated:
        bus.write(f"已更新：{outcome.before[:9]} -> {outcome.after[:9]}（{outcome.route}）")
    elif not outcome.diverged:
        if outcome.route:
            bus.write(f"已是最新：{outcome.after[:9]}")
        else:
            bus.write("未能确认远端更新，继续使用本地版本")
    return outcome

