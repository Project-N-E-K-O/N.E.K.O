"""Configuration for the N.E.K.O dev launcher.

The file is TOML so it stays readable next to ``dev_launcher.toml.example``.
Every table is optional; sensible defaults come from the dataclasses below.
"""

from __future__ import annotations

import dataclasses
import math
import tomllib
from pathlib import Path

DEFAULT_LAUNCH_COMMAND = ("uv", "run", "python", "launcher.py")
DEFAULT_UPDATE_TIMEOUT_SECONDS = 30.0
DEFAULT_UV_SYNC_TIMEOUT_SECONDS = 1800.0
DEFAULT_BUILD_TIMEOUT_SECONDS = 1800.0
DEFAULT_STARTUP_TIMEOUT_SECONDS = 45.0
DEFAULT_STARTUP_SLOW_SECONDS = 180.0
DEFAULT_ELAPSED_LABEL_SECONDS = 12.0


class ConfigError(RuntimeError):
    """The configuration cannot be used as written."""


def without_implicit_sync(command: tuple[str, ...]) -> tuple[str, ...]:
    """Add ``--no-sync`` to a ``uv run ...`` command; leave any other command alone.

    ``uv run`` syncs the environment before starting Python. Once an explicit
    ``uv sync`` has failed (offline, an uncached package), that implicit sync fails
    the same way, so the fallback "keep the existing environment" has to reach the
    launch command too.
    """
    if len(command) >= 2 and command[0] == "uv" and command[1] == "run" and "--no-sync" not in command:
        return (command[0], command[1], "--no-sync", *command[2:])
    return command


@dataclasses.dataclass(frozen=True)
class RepoConfig:
    path: Path
    branch: str = "main"


@dataclasses.dataclass(frozen=True)
class UpdateConfig:
    enabled: bool = True
    timeout_seconds: float = DEFAULT_UPDATE_TIMEOUT_SECONDS
    mirrors: tuple[str, ...] = ()
    remote: str = "origin"


@dataclasses.dataclass(frozen=True)
class FrontendConfig:
    mode: str = "build"
    dev_servers: tuple[str, ...] = ("plugin-manager",)
    dev_port: int = 5173
    dev_start_timeout_seconds: float = 60.0
    build_script: str | None = None
    build_timeout_seconds: float = DEFAULT_BUILD_TIMEOUT_SECONDS
    on_build_failure: str = "fail"


@dataclasses.dataclass(frozen=True)
class FastGithubConfig:
    enabled: bool = False
    proxy: str = "http://127.0.0.1:38457"
    probe_timeout_seconds: float = 1.5


@dataclasses.dataclass(frozen=True)
class LaunchConfig:
    enabled: bool = True
    command: tuple[str, ...] = DEFAULT_LAUNCH_COMMAND
    stdout_encoding: str = "utf-8"
    extra_args: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class StartupConfig:
    """How long to wait, and when the "already waited" hint appears."""

    timeout_seconds: float = DEFAULT_STARTUP_TIMEOUT_SECONDS
    slow_seconds: float = DEFAULT_STARTUP_SLOW_SECONDS
    show_elapsed_after_seconds: float = DEFAULT_ELAPSED_LABEL_SECONDS
    reuse_existing: bool = True


@dataclasses.dataclass(frozen=True)
class LauncherConfig:
    repo: RepoConfig
    update: UpdateConfig = dataclasses.field(default_factory=UpdateConfig)
    frontend: FrontendConfig = dataclasses.field(default_factory=FrontendConfig)
    fastgithub: FastGithubConfig = dataclasses.field(default_factory=FastGithubConfig)
    launch: LaunchConfig = dataclasses.field(default_factory=LaunchConfig)
    startup: StartupConfig = dataclasses.field(default_factory=StartupConfig)
    state_path: Path | None = None
    config_path: Path | None = None
    # Explicit CLI recovery; never enabled by TOML.
    recover_update: bool = False


def _table(raw: dict, key: str) -> dict:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a table, got {type(value).__name__}")
    return value


def _bool(value: object, key: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"'{key}' must be true/false, got {value!r}")
    return value


def _str(value: object, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{key}' must be a non-empty string, got {value!r}")
    return value.strip()


def _num(value: object, key: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"'{key}' must be a number, got {value!r}")
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"'{key}' must be a finite positive number, got {value!r}")
    return float(value)


def _remote(value: object) -> str:
    """Reject any remote other than ``origin``: only origin gets the official check."""
    remote = _str(value, "update.remote")
    if remote != "origin":
        raise ConfigError(
            "'update.remote' must be 'origin'; the official-repository check only covers origin. "
            "Use 'update.mirrors' for an alternative mirror."
        )
    return remote


def _str_list(value: object, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    raise ConfigError(f"'{key}' must be a string or a list of strings")


def load_config(path: Path) -> LauncherConfig:
    path = path.expanduser().resolve()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must contain a TOML table")

    repo_raw = _table(raw, "repo")
    repo_path_raw = repo_raw.get("path")
    if not isinstance(repo_path_raw, str) or not repo_path_raw.strip():
        raise ConfigError("'repo.path' is required")
    repo_path = Path(repo_path_raw).expanduser()
    if not repo_path.is_absolute():
        repo_path = (path.parent / repo_path).resolve()
    repo = RepoConfig(path=repo_path, branch=_str(repo_raw.get("branch", "main"), "repo.branch"))

    update_raw = _table(raw, "update")
    on_dirty = update_raw.get("on_dirty", "skip")
    if on_dirty != "skip":
        raise ConfigError(
            "'update.on_dirty' only supports 'skip'; a dirty tree is never stashed. "
            "Use scripts/maintain_local.py to merge local changes."
        )
    update = UpdateConfig(
        enabled=_bool(update_raw.get("enabled", True), "update.enabled"),
        timeout_seconds=_num(update_raw.get("timeout_seconds", 30), "update.timeout_seconds"),
        mirrors=_str_list(update_raw.get("mirrors"), "update.mirrors"),
        remote=_remote(update_raw.get("remote", "origin")),
    )

    frontend_raw = _table(raw, "frontend")
    mode = frontend_raw.get("mode", "build")
    if not isinstance(mode, str) or mode not in {"build", "dev"}:
        raise ConfigError("'frontend.mode' must be 'build' or 'dev'")
    on_build_failure = frontend_raw.get("on_build_failure", "fail")
    if not isinstance(on_build_failure, str) or on_build_failure not in {"fail", "warn"}:
        raise ConfigError("'frontend.on_build_failure' must be 'fail' or 'warn'")
    frontend = FrontendConfig(
        mode=str(mode),
        dev_servers=_str_list(frontend_raw.get("dev_servers"), "frontend.dev_servers")
        or FrontendConfig.dev_servers,
        dev_port=int(_num(frontend_raw.get("dev_port", 5173), "frontend.dev_port")),
        dev_start_timeout_seconds=_num(
            frontend_raw.get("dev_start_timeout_seconds", 60), "frontend.dev_start_timeout_seconds"
        ),
        build_script=frontend_raw.get("build_script"),
        build_timeout_seconds=_num(
            frontend_raw.get("build_timeout_seconds", 1800), "frontend.build_timeout_seconds"
        ),
        on_build_failure=str(on_build_failure),
    )

    fastgithub_raw = _table(raw, "fastgithub")
    fastgithub = FastGithubConfig(
        enabled=_bool(fastgithub_raw.get("enabled", False), "fastgithub.enabled"),
        proxy=_str(fastgithub_raw.get("proxy", "http://127.0.0.1:38457"), "fastgithub.proxy"),
        probe_timeout_seconds=_num(
            fastgithub_raw.get("probe_timeout_seconds", 1.5), "fastgithub.probe_timeout_seconds"
        ),
    )

    launch_raw = _table(raw, "launch")
    launch = LaunchConfig(
        enabled=_bool(launch_raw.get("enabled", True), "launch.enabled"),
        command=_str_list(launch_raw.get("command"), "launch.command") or DEFAULT_LAUNCH_COMMAND,
        stdout_encoding=_str(launch_raw.get("stdout_encoding", "utf-8"), "launch.stdout_encoding"),
        extra_args=_str_list(launch_raw.get("extra_args"), "launch.extra_args"),
    )

    startup_raw = _table(raw, "startup")
    startup = StartupConfig(
        timeout_seconds=_num(startup_raw.get("timeout_seconds", 45), "startup.timeout_seconds"),
        slow_seconds=_num(startup_raw.get("slow_seconds", 180), "startup.slow_seconds"),
        show_elapsed_after_seconds=_num(
            startup_raw.get("show_elapsed_after_seconds", 12),
            "startup.show_elapsed_after_seconds",
        ),
        reuse_existing=_bool(startup_raw.get("reuse_existing", True), "startup.reuse_existing"),
    )

    state_raw = raw.get("state") or {}
    if not isinstance(state_raw, dict):
        raise ConfigError("[state] must be a table")
    state_path: Path | None = None
    if state_raw.get("path") is not None:
        state_path = Path(_str(state_raw["path"], "state.path")).expanduser()
        if not state_path.is_absolute():
            state_path = (path.parent / state_path).resolve()

    return LauncherConfig(
        repo=repo,
        update=update,
        frontend=frontend,
        fastgithub=fastgithub,
        launch=launch,
        startup=startup,
        state_path=state_path,
        config_path=path,
    )


def example_toml() -> str:
    return """\
# N.E.K.O 开发版启动器配置。
# 复制为 dev_launcher.toml，把 repo.path 改成你的主仓库路径。

[repo]
path = "D:/path/to/N.E.K.O"
branch = "main"

[update]
enabled = true
timeout_seconds = 30
# 可选镜像，在直连之前按顺序尝试。
# 配置镜像 = 完全信任它提供的代码：不会与官方仓库做任何签名或哈希校验。
mirrors = []
# 只能是 origin：官方仓库校验只覆盖 origin，其它值会在启动前报错。
remote = "origin"

[frontend]
mode = "build"             # build | dev
dev_servers = ["plugin-manager"]
dev_port = 5173
dev_start_timeout_seconds = 60
on_build_failure = "fail"  # fail | warn（产物缺失/过期/与模板不一致时的策略）

[fastgithub]
# 默认关闭。本工具不安装 FastGithub、不装根证书，只探测本机是否已有实例在监听。
# 自行安装并信任其证书意味着接受相应风险。
enabled = false
proxy = "http://127.0.0.1:38457"

[launch]
enabled = true
command = ["uv", "run", "python", "launcher.py"]
stdout_encoding = "utf-8"

[startup]
timeout_seconds = 45       # 起过后端仍存活时自动延长到 slow_seconds
slow_seconds = 180
show_elapsed_after_seconds = 12

[state]
# 记录「依赖 / 前端构建 / npm 安装」未完成状态的文件。
# 默认写在配置文件旁边（dev_launcher.toml -> dev_launcher.state.json）；
# 仓库根目录下的该文件名已被 .gitignore 忽略，不会把工作区弄脏。
# path = "D:/somewhere/dev_launcher.state.json"
"""
