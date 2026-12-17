"""Turn a failed start into a reason a user can act on, plus a diagnosable report."""

from __future__ import annotations

import dataclasses
import platform
import re
import subprocess
import sys
from pathlib import Path

# Git quotes remote URLs in errors, and the launcher embeds them in status lines.
# Match whole URL tokens so a literal '@' in a repository path is not user info.
_URL_OR_PROXY = re.compile(
    r'(?P<url>[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>"`（）]+)'
    r'|(?P<bare>(?<![\w.%+@:/-])[\w.%+-]+:[^\s/?#<>"`（）]*@)(?=[\w\[])'
)
_URL_AUTHORITY = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/?#]*)")
_URL_SUFFIX = re.compile(r"[?#].*")


def _redact_authority(match: re.Match[str]) -> str:
    authority = match[2]
    _, separator, host = authority.rpartition("@")
    return match[1] + ("[redacted]@" + host if separator else authority)


def _redact_url_match(match: re.Match[str]) -> str:
    if match["bare"]:
        return "[redacted]@"
    url = match["url"]
    # Query keys are not standardized; signed URLs may put the entire token
    # in either the query or fragment. Do not try to enumerate secret keys.
    suffix = _URL_SUFFIX.search(url)
    if suffix is None:
        return _URL_AUTHORITY.sub(_redact_authority, url)
    visible = _URL_AUTHORITY.sub(_redact_authority, url[:suffix.start()])
    tail = suffix[0]
    return visible + tail[0] + "[redacted]" + tail[len(tail.rstrip("')")):]


def redact_url_credentials(text: str, *, bare_proxy: bool = False) -> str:
    """Redact URL user info, queries and fragments from display text only."""
    if bare_proxy and "://" not in text:
        # An explicitly configured proxy can use a bare, token-only login,
        # which would otherwise be indistinguishable from an email address.
        return _URL_OR_PROXY.sub(_redact_url_match, f"http://{text}").removeprefix("http://")
    return _URL_OR_PROXY.sub(_redact_url_match, text)

#: Order matters: the first matching pattern wins.
_RULES: tuple[tuple[str, str], ...] = (
    ("frontend bundle", "前端构建产物缺失、过期或与模板不一致（请先运行 build_frontend 重新构建）"),
    ("前端产物", "前端构建产物缺失、过期或与模板不一致（请先运行 build_frontend 重新构建）"),
    ("permission", "权限不足（文件或目录不可写，或被杀毒软件拦截）"),
    ("access is denied", "权限不足（文件或目录不可写，或被杀毒软件拦截）"),
    ("winerror 5", "权限不足（文件或目录不可写，或被杀毒软件拦截）"),
    ("no such file", "缺少文件（依赖或资源没有安装完整）"),
    ("not found", "缺少文件（依赖或资源没有安装完整）"),
    ("filenotfound", "缺少文件（依赖或资源没有安装完整）"),
    ("modulenotfound", "依赖缺失（请在仓库里执行 uv sync）"),
    ("address already in use", "端口被占用（已有 N.E.K.O 或其它程序占用）"),
    ("winerror 10048", "端口被占用（已有 N.E.K.O 或其它程序占用）"),
    ("unable to resolve host", "网络不可用（DNS 解析失败）"),
    ("could not resolve", "网络不可用（DNS 解析失败）"),
    ("failed to connect", "网络不可用（连接失败）"),
    ("timed out", "超时（网络或启动时间过长）"),
    ("timeout", "超时（网络或启动时间过长）"),
    ("not a git repository", "仓库路径不对（不是 git 仓库）"),
    ("merge conflict", "工作区有冲突（请先手动处理）"),
)


@dataclasses.dataclass(frozen=True)
class Failure:
    """A classified startup failure."""

    title: str
    reason: str
    detail: str = ""
    exit_code: int | None = None
    log_tail: tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        text = self.reason if not self.detail else f"{self.reason}\n\n{self.detail}"
        if self.exit_code is not None:
            text += f"\n\n退出码：{self.exit_code}"
        return redact_url_credentials(text)


def classify(text: str) -> str:
    """Map a free-form error blob to one of the short reason labels."""
    lowered = text.lower()
    for needle, label in _RULES:
        if needle in lowered:
            return label
    return "启动失败（原因未归类，请看诊断报告）"


def build_failure(
    text: str,
    *,
    exit_code: int | None = None,
    log_tail: tuple[str, ...] = (),
) -> Failure:
    safe_text = redact_url_credentials(text)
    return Failure(
        title="N.E.K.O 启动失败",
        reason=classify(safe_text),
        detail=safe_text.strip()[:2000],
        exit_code=exit_code,
        log_tail=tuple(redact_url_credentials(line) for line in log_tail),
    )


def port_owners(ports: tuple[int, ...]) -> dict[int, list[str]]:
    """Best-effort PID list for ports that are already listening."""
    owners: dict[int, list[str]] = {}
    if not ports:
        return owners
    if sys.platform == "win32":
        try:
            completed = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return owners
        for line in completed.stdout.splitlines():
            parts = line.split()
            if len(parts) < 5 or parts[3] != "LISTENING":
                continue
            local = parts[1].rsplit(":", 1)
            if len(local) != 2 or not local[1].isdigit():
                continue
            port = int(local[1])
            if port in ports:
                owners.setdefault(port, []).append(parts[4])
        return owners
    return owners


def diagnostics_report(
    *,
    failure: Failure | None,
    repo: Path | None,
    branch: str,
    head: str,
    config_path: Path | None,
    log_text: str,
    ports: tuple[int, ...] = (),
) -> str:
    """Everything a maintainer needs, in one copyable block."""
    lines = [
        "=== N.E.K.O 开发版启动器 诊断报告 ===",
        f"时间：{__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S}",
        f"系统：{platform.platform()}  Python {platform.python_version()}",
        f"仓库：{repo}",
        f"分支：{branch}  HEAD：{head[:12] or '?'}",
        f"配置：{config_path}",
    ]
    if failure is not None:
        lines.append(f"原因：{failure.reason}")
        if failure.detail:
            lines.append(f"详情：{failure.detail}")
        if failure.exit_code is not None:
            lines.append(f"退出码：{failure.exit_code}")
    owners = port_owners(ports)
    if owners:
        lines.append("端口占用：")
        for port, pids in owners.items():
            lines.append(f"  {port} <- PID {', '.join(pids)}")
    lines.append("")
    lines.append("--- 最近日志 ---")
    lines.append(log_text or "（无）")
    return redact_url_credentials("\n".join(lines))

