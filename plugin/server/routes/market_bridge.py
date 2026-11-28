"""Market Bridge: bidirectional coordination between local clients and plugin markets.

Capabilities:
1. Market frontend detects local client status.
2. Market triggers plugin installation through URL download, validation, and install.
3. List locally installed plugins for Market installed-state indicators.
4. Query install-task progress.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import dataclasses
import errno
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import threading
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Iterable, Literal, TYPE_CHECKING, get_args
from urllib.parse import quote, urlparse, urlencode
from uuid import NAMESPACE_URL, UUID, uuid5

if TYPE_CHECKING:
    import httpx
from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from utils.deployment import has_forwarding_metadata
from utils.file_utils import atomic_write_json, scrub_non_finite_numbers
from utils.social_base import social_base_url, validate_http_url

from plugin.server.application.plugins.capability_analysis_service import (
    notify_install_committed_async,
)
from plugin.server.application.plugin_cli import get_plugin_cli_service
from plugin.logging_config import get_logger
from plugin.core.plugin_layout import PluginLayout, resolve_plugin_layout
from plugin.core.package_limits import MAX_PLUGIN_PACKAGE_BYTES
from plugin.utils.http_imports import ensure_httpx, load_httpx
from plugin.server.infrastructure.package_download import (
    PackageDownloadDeadline,
    PackageDownloadWriteError,
    PackageSizeExceeded,
    cleanup_download_file as _cleanup_download_file,
    warm_package_connections,
)
from plugin.server.infrastructure.package_sources import (
    GITHUB_DOWNLOAD_SOURCES,
    DownloadPreferences,
    download_candidates,
    is_github_release,
    load_preferences,
    read_preferences,
    reset_transfer_history,
    save_preferences,
    validate_preferences,
    warmup_urls,
)
from plugin.server.infrastructure.package_transfer import RACE_WIDTH, download_package
from plugin.server.application.install_source import (
    InstallSourceError,
    InstallSourceManager,
    LockEntry,
    SourceDetailMarket,
    classify_plugin_path,
    get_install_source_manager,
)
from plugin.server.application.install_source.scanner import PluginDirectoryScanner
from plugin.server.application.plugin_cli.paths import PluginCliPathPolicy
from plugin.server.application.plugins.operation_lock import serialized_plugin_operation
from plugin.server.application.plugins.permission_service import (
    bind_entry_permission_source,
)
from plugin.server.application.plugins.installation_transactions import (
    ReplacePluginError,
    ReplacePluginResult,
    is_manual_takeover_entry,
    manual_takeover_snapshot_sha256,
    replace_plugin,
)
from plugin.server.application.plugins.source_switch import SourceSwitchError
from plugin.server.domain.errors import ServerDomainError
from plugin.settings import (
    MARKET_API_URL,
    MARKET_WEB_URL,
    NEKO_AUTH_CLIENT_ID,
    NEKO_AUTH_URL,
)

router = APIRouter(prefix="/market", tags=["market-bridge"])
logger = get_logger("server.routes.market_bridge")

def _inspect_package_sync(package_path: Path):
    from plugin.neko_plugin_cli.public import inspect_package

    return inspect_package(package_path)


# -- Bridge Token: local security token --
# Generate at each service startup, blocking unauthorized malicious-page access to local APIs.
# Market frontends acquire it through neko:// or manual user pairing.
_BRIDGE_TOKEN: str = secrets.token_urlsafe(32)

# In-memory install tasks, cleared on restart.
_tasks: dict[str, dict[str, Any]] = {}
_task_workers: dict[str, asyncio.Task[None]] = {}
_TASK_TTL_SECONDS = 60 * 60
_TASK_MAX_ENTRIES = 200
_MARKET_RELEASE_CHECK_TIMEOUT = 10.0

# Short-lived one-time pairing codes, consumed immediately on successful exchange.
_ONE_TIME_CODES: dict[str, float] = {}
_ONE_TIME_CODE_TTL_SECONDS = 5 * 60

# Persist OAuth state in local user storage for the local plugin panel only.
_OAUTH_CLIENT_ID = NEKO_AUTH_CLIENT_ID
_OAUTH_SCOPE = "openid email profile offline"
_OAUTH_SCOPE_ALIASES = {"offline": "offline_access"}
_OAUTH_REDIRECT_PATH = "/market/oauth/callback"
_OAUTH_SESSION_TTL_SECONDS = 5 * 60
_OAUTH_EXPIRE_SKEW_SECONDS = 60
_MARKET_USER_STATUS_TTL_SECONDS = 60
_ACCOUNT_SUMMARY_TTL_SECONDS = 30
_NEKO_STATE_DIR = Path.home() / ".neko"
_OAUTH_PENDING_FILE = _NEKO_STATE_DIR / "market_oauth_pending.json"
_OAUTH_CALLBACK_FILE = _NEKO_STATE_DIR / "oauth_callback.json"
_OAUTH_TOKEN_FILE = _NEKO_STATE_DIR / "market_auth.json"
_OAUTH_REFRESH_LOCK = asyncio.Lock()
_OAUTH_STATE_FILE_LOCK = threading.RLock()
_ACCOUNT_SUMMARY_LOCK = asyncio.Lock()
_ACCOUNT_SUMMARY_CACHE: dict[str, Any] | None = None

# Download limits.
_DOWNLOAD_MAX_BYTES = MAX_PLUGIN_PACKAGE_BYTES
# httpx timeouts apply per phase, connection/read/write; servers steadily trickling timely bytes
# never trigger them, so independently bound total duration. _fetch_market_release already uses
# asyncio.timeout for the same reason, noting phase timeouts do not bound total
# response time. At the 500 MiB limit, 1800 s implies about 284 KiB/s minimum sustained throughput;
# slower downloads are effectively stalled, and callers can retry through direct GitHub fallback.
_DOWNLOAD_TOTAL_TIMEOUT = 1800.0
_ALLOWED_SUFFIXES = frozenset({".neko-plugin", ".neko-bundle"})
# Serializes the read-then-write of PUT /download-preferences.
_DOWNLOAD_PREFERENCES_LOCK = asyncio.Lock()

# Probe settings for the knowledge market's GitHub Release mirror speed test.
_GITHUB_PROXY_PROBE_TIMEOUT = 8.0
_GITHUB_PROXY_PROBE_CONCURRENCY = 3


@dataclasses.dataclass(frozen=True)
class _DownloadRoute:
    """How one install fetches a GitHub release: ranked routes, one deadline."""

    candidates: tuple[tuple[str, str], ...]
    # A specified mirror that fails is retried once straight from GitHub.
    direct_fallback: bool
    deadline: float

    def direct_only(self) -> "_DownloadRoute":
        """The same deadline, fetched as one plain download from GitHub."""
        return dataclasses.replace(self, candidates=(), direct_fallback=False)


async def _warm_package_routes(url: str, preferences: DownloadPreferences) -> None:
    """Pre-connect every origin the download's opening race will reach.

    That is each route the race opens first and, for a direct route, the
    asset host GitHub redirects to.
    """
    if not is_github_release(url):
        return
    candidates = download_candidates(url, preferences)
    await warm_package_connections(warmup_urls(candidates[:RACE_WIDTH]))


async def _cancel_and_wait(task_or_tasks: asyncio.Task[Any] | Iterable[asyncio.Task[Any]]) -> None:
    """Cancel tasks and await their cleanup before proceeding."""
    tasks = [task_or_tasks] if isinstance(task_or_tasks, asyncio.Task) else list(task_or_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _normalize_required_sha256(value: str | None) -> str:
    """Normalize Market package hash; Market installs must never skip it."""

    raw = (value or "").strip().lower()
    if (
        not raw
        or raw == "0" * 64
        or len(raw) != 64
        or not all(c in "0123456789abcdef" for c in raw)
    ):
        raise ValueError(
            "package_sha256 is required for Market install and must be a "
            "64-character lowercase/uppercase hex SHA256 digest"
        )
    return raw


def get_bridge_token() -> str:
    """Get the current bridge token for URI-scheme handlers."""
    return _BRIDGE_TOKEN


def _main_server_port() -> int:
    """Return main service runtime ports dynamically from config.MAIN_SERVER_PORT.

    Launchers switch this value to fallback ports after conflicts; import config
    to read current values rather than freeze them at module import.
    """

    try:
        import config

        return int(config.MAIN_SERVER_PORT)
    except Exception:  # pragma: no cover - Prevent config errors crashing bridge file writes.
        return 48911


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().strip("[]").lower()
    return normalized in {"localhost", "127.0.0.1", "::1"}


def market_uses_environment_proxy(url: str) -> bool:
    """Route the configured market through environment proxies only when public.

    Loopback HTTP, ``localhost`` and non-global IP literals (a self-hosted LAN
    or CGNAT/VPN market addressed by IP) stay direct. Host names such as
    ``nas.local`` are not resolved here; route them with ``NO_PROXY``.
    Publication and subscription download share this one rule.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").strip("[]").lower().rstrip(".")
    if parsed.scheme != "https" or not host:
        return False
    if _is_loopback_host(host) or host.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    # ``is_global`` also excludes shared CGNAT space (100.64/10, e.g. Tailscale).
    return address.is_global


def market_client_options(url: str) -> dict[str, Any]:
    """HTTPX options for one market hop: proxies only for public markets.

    ``trust_env=False`` bypasses proxies but would also drop the user's
    ``SSL_CERT_FILE``/``SSL_CERT_DIR`` trust for a self-hosted HTTPS market,
    so a direct hop keeps that certificate configuration explicitly.
    """
    if market_uses_environment_proxy(url):
        return {"trust_env": True}
    try:
        secure = urlparse(url).scheme == "https"
    except ValueError:
        secure = False
    if not secure:
        # Plain loopback HTTP has no TLS; never fail it on a CA setting.
        return {"trust_env": False}
    import httpx

    return {"trust_env": False, "verify": httpx.create_ssl_context(trust_env=True)}


def _is_local_bridge_origin(origin: str, expected_ports: set[int]) -> bool:
    try:
        parsed = urlparse(origin)
        port = parsed.port or 80
    except ValueError:
        return False
    if parsed.scheme != "http" or not parsed.hostname or not _is_loopback_host(parsed.hostname):
        return False
    if parsed.username or parsed.password or parsed.path not in ("", "/"):
        return False
    if parsed.params or parsed.query or parsed.fragment:
        return False
    return port in expected_ports


def _require_local_bridge_token_access(request: Request) -> None:
    """Allow bridge-token only to the local plugin-manager origin.

    Remote Market origins are intentionally excluded here even when CORS trusts
    them; remote pages must pair through /token-exchange instead.

    The manager page is served by Main (packaged) or by this server
    directly; a POST carries its Origin, so the origin may be Main's port or
    the port this request reached. The Vite dev server (5173) is not trusted:
    its proxy rewrites the Origin of the requests it forwards to the backend's
    own, so any other page on that port is still refused.
    """

    if request.scope.get("neko.market_remote_authorized") or has_forwarding_metadata(request.headers):
        raise HTTPException(status_code=403, detail="仅允许本地同源访问")

    host_header = request.headers.get("host", "")
    try:
        parsed_host = urlparse(f"//{host_header}")
        host = parsed_host.hostname or ""
        request_port = parsed_host.port or 80
    except ValueError:
        host = ""
        request_port = 0
    client_host = request.client.host if request.client else ""
    if not _is_loopback_host(client_host) or not _is_loopback_host(host):
        raise HTTPException(status_code=403, detail="仅允许本地同源访问")

    origin = request.headers.get("origin")
    expected_ports = {request_port, _main_server_port()}
    if origin and not _is_local_bridge_origin(origin, expected_ports):
        raise HTTPException(status_code=403, detail="仅允许本地同源访问")


def write_bridge_token_file(directory: Path) -> Path:
    """Write bridge tokens to files for external-process access."""
    directory.mkdir(parents=True, exist_ok=True)
    token_file = directory / "bridge.json"
    one_time_code = _issue_one_time_code()
    token_file.write_text(
        json.dumps(
            {
                "token": _BRIDGE_TOKEN,
                "port": _main_server_port(),
                "one_time_code": one_time_code,
                "one_time_code_expires_in": _ONE_TIME_CODE_TTL_SECONDS,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    try:
        token_file.chmod(0o600)
    except OSError as exc:
        logger.warning("Failed to tighten bridge token file permissions: {}", exc)
    logger.info("Bridge token written to {}", token_file)
    return token_file


def _issue_one_time_code() -> str:
    _cleanup_one_time_codes()
    code = secrets.token_urlsafe(18)
    _ONE_TIME_CODES[code] = time.time() + _ONE_TIME_CODE_TTL_SECONDS
    return code


def _cleanup_one_time_codes(now: float | None = None) -> None:
    current = time.time() if now is None else now
    expired = [code for code, expires_at in _ONE_TIME_CODES.items() if expires_at <= current]
    for code in expired:
        _ONE_TIME_CODES.pop(code, None)


def _consume_one_time_code(code: str) -> bool:
    now = time.time()
    _cleanup_one_time_codes(now)
    # compare_digest rejects non-ASCII str; compare bytes so a crafted code
    # gets a 403 instead of a 500. A lone surrogate cannot be encoded.
    try:
        supplied = code.encode("utf-8")
    except UnicodeEncodeError:
        return False
    for stored_code, expires_at in list(_ONE_TIME_CODES.items()):
        if expires_at > now and secrets.compare_digest(stored_code.encode("utf-8"), supplied):
            _ONE_TIME_CODES.pop(stored_code, None)
            return True
    return False


def _is_task_running(task_id: str, task: Mapping[str, Any]) -> bool:
    worker = _task_workers.get(task_id)
    if worker is not None and callable(getattr(worker, "done", None)):
        return not worker.done()
    return task.get("completed_at") is None


def _cleanup_tasks() -> None:
    now = time.time()
    expired = [
        task_id
        for task_id, task in _tasks.items()
        if not _is_task_running(task_id, task)
        and now - float(task.get("completed_at") or task.get("created_at") or 0) > _TASK_TTL_SECONDS
    ]
    for task_id in expired:
        _tasks.pop(task_id, None)
        _task_workers.pop(task_id, None)

    if len(_tasks) <= _TASK_MAX_ENTRIES:
        return
    overflow = len(_tasks) - _TASK_MAX_ENTRIES
    terminal = [
        item for item in _tasks.items()
        if not _is_task_running(item[0], item[1])
    ]
    ordered = sorted(
        terminal,
        key=lambda item: (float(item[1].get("completed_at") or item[1].get("created_at") or 0), item[0]),
    )
    for task_id, _task in ordered[:overflow]:
        _tasks.pop(task_id, None)
        _task_workers.pop(task_id, None)


def _plugin_config_roots() -> tuple[Path, ...]:
    policy = PluginCliPathPolicy.from_settings()
    roots: list[Path] = []
    for root in (policy.builtin_plugins_root, policy.user_plugins_root):
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def _read_plugin_toml_metadata(manifest: Path) -> tuple[str | None, str]:
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        # Expected: the upgrade path probes the builtin root for a same-id
        # plugin that a Market install may be overriding; most have none.
        logger.debug("Plugin manifest not found: {}", manifest)
        return None, ""
    except (OSError, tomllib.TOMLDecodeError) as exc:
        logger.warning("Failed to read plugin manifest {}: {}", manifest, exc)
        return None, ""

    plugin_table = data.get("plugin")
    if not isinstance(plugin_table, dict):
        return None, ""
    plugin_id = plugin_table.get("id")
    if not isinstance(plugin_id, str) or not plugin_id.strip():
        return None, ""
    version = plugin_table.get("version")
    return plugin_id.strip(), version.strip() if isinstance(version, str) else ""


def _read_plugin_toml_id(manifest: Path) -> str | None:
    return _read_plugin_toml_metadata(manifest)[0]


# -- Request/response models --


class MarketStatusResponse(BaseModel):
    online: bool = True
    version: str = "0.1.0"
    protocol_version: int = 1
    client_name: str = "N.E.K.O Plugin Server"
    installed_count: int = 0
    token_required: bool = True
    market_url: str = ""
    market_web_url: str = ""


class MarketInstallRequest(BaseModel):
    """Market-triggered install requests.

    v2, design section 3.4.1, adds mode/channel/published_at to existing fields,
    distinguishing install/upgrade/reinstall and passing Market's known publication
    evidence into lock entries.
    """
    package_url: str = Field(..., description="插件包下载 URL")
    canonical_package_url: str | None = Field(
        default=None,
        description="Market 提供的原始插件包 URL；镜像传输时用于保留安装来源记录",
    )
    package_sha256: str = Field(
        ...,
        description="包文件 SHA256。Market 一键安装必须提供合法 64 位 hex，客户端会强制校验。",
    )
    payload_hash: str | None = Field(None, description="可选的 payload hash 二次校验")
    plugin_id: str | None = Field(None, description="Market 侧的插件标识")
    version: str | None = Field(None, description="版本号")
    # v2 passes stable/beta channels to clients so lock entries retain complete evidence.
    channel: str | None = Field(
        default=None,
        description="Market 上 latest_version.channel；None 时按 'stable' 处理",
    )
    published_at: str | None = Field(
        default=None,
        description="Market 上 latest_version.created_at；None 时由客户端兜底为当前时间",
    )
    # v2 selects install/upgrade/reinstall; older clients omitting mode default to install.
    mode: Literal["install", "upgrade", "reinstall", "override_builtin"] = Field(
        default="install",
        description=(
            "install=全新安装；upgrade=覆盖旧版本；reinstall=同版本重装；"
            "override_builtin=以 Market 版本覆盖同 ID 的内置插件"
        ),
    )
    # v2 Option C validates plugin identity: pass Market slugs through,
    # compare with unpacked plugin.toml [plugin].id; warn on install mismatches,
    # reject/roll back upgrade/reinstall mismatches.
    expected_plugin_toml_id: str | None = Field(
        default=None,
        description=(
            "Market 上的 plugin.slug；客户端 unpack 后会和包内 plugin.toml "
            "的 id 字段比对。install 不一致只 warn；upgrade/reinstall "
            "不一致会拒绝并回滚"
        ),
    )
    # Keep Market installs aligned with imported packages: an existing plugin
    # directory is a conflict, never a request to create ``plugin_1``.  Accept
    # the legacy value so cached Market clients remain compatible, then
    # normalise it to the non-renaming behaviour.
    on_conflict: str = Field(default="fail", pattern=r"^(fail|rename)$")
    require_confirm: bool = Field(default=True, description="是否需要用户确认")
    confirmation_token: str | None = Field(
        default=None,
        description="override_builtin 预检返回、与当前覆盖计划绑定的确认令牌",
    )
    verified_builtin_manifest_sha256: str | None = Field(
        default=None,
        exclude=True,
        repr=False,
        description="服务端内部传递的已确认 builtin manifest 指纹",
    )
    verified_manual_snapshot_sha256: str | None = Field(
        default=None,
        exclude=True,
        repr=False,
        description="服务端内部传递的已确认 manual ownership/content 指纹",
    )

    @field_validator("package_sha256", mode="before")
    @classmethod
    def _validate_package_sha256(cls, value: object) -> str:
        return _normalize_required_sha256(str(value) if value is not None else None)

    @field_validator("on_conflict")
    @classmethod
    def _normalize_on_conflict(cls, value: str) -> str:
        del cls
        return "fail" if value == "rename" else value


class MarketInstallResponse(BaseModel):
    task_id: str
    status: str  # "pending" | "downloading" | "installing" | "completed" | "failed"
    message: str = ""


class MarketOverrideConfirmationResponse(BaseModel):
    plugin_id: str
    current_version: str
    target_version: str
    confirmation_token: str
    builtin_manifest_sha256: str = Field(default="", exclude=True, repr=False)


class MarketManualTakeoverConfirmationResponse(BaseModel):
    plugin_id: str
    current_version: str
    target_version: str
    confirmation_token: str
    manual_snapshot_sha256: str = Field(default="", exclude=True, repr=False)


class MarketTaskStatus(BaseModel):
    task_id: str
    status: str
    stage: str = "pending"
    progress: float = 0.0  # 0.0 ~ 1.0
    message: str = ""
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    active_sources: list[str] = Field(default_factory=list)
    result: dict[str, Any] | None = None
    # v2 R10.1/R10.2 retains error messages for older frontend display, adding error_code
    # for stable upgrade_rollback_completed/package_id_change/etc. recognition.
    error: str | None = None
    error_code: str | None = None
    error_details: dict[str, Any] | None = None
    retryable: bool | None = None
    created_at: float = 0.0
    completed_at: float | None = None
    install_source_warning: str | None = None
    rollback: dict[str, Any] | None = None
    cancel_requested: bool = False


class MarketInstalledPlugin(BaseModel):
    plugin_id: str
    path: str
    effective_source: Literal["builtin", "market", "manual", "imported", "unknown"] = "unknown"
    effective_version: str = ""
    market_installed: bool = False
    builtin_version: str = ""
    latest_market_version: str = ""
    # v2 R6.1/R6.6/design section 3.5 exposes yank/channel/version comparisons
    # without another request. Project only channel="market" entries;
    # nonmarket or absent lock entries yield None.
    latest_install_source: dict[str, Any] | None = None


class MarketInstalledResponse(BaseModel):
    installed: list[MarketInstalledPlugin]
    count: int


class MarketTokenExchangeRequest(BaseModel):
    """Token-exchange requests after neko:// callbacks."""
    one_time_code: str = Field(min_length=1, max_length=128)


class MarketTokenExchangeResponse(BaseModel):
    bridge_token: str
    expires_in: int | None = None  # None means no expiration before restart.


class MarketBridgeTokenResponse(BaseModel):
    """Let same-origin plugin-manager frontends obtain bridge tokens directly."""
    bridge_token: str
    port: int = 48911


class MarketPairCodeResponse(BaseModel):
    """A one-time code the local manager hands to a remote Market page."""
    one_time_code: str
    # Main's port, like bridge.json: the Market page reaches this server
    # through Main's /market proxy, which passes CORS headers back unchanged.
    port: int = 48911
    expires_in: int = _ONE_TIME_CODE_TTL_SECONDS


class MarketOAuthStartResponse(BaseModel):
    auth_url: str
    state: str
    expires_in: int = _OAUTH_SESSION_TTL_SECONDS


MarketOAuthState = Literal[
    "ready",
    "token_rejected",
    "forbidden",
    "identity_conflict",
    "unavailable",
    "invalid_response",
]
AuthOAuthState = Literal["ready", "pending"]


class MarketOAuthStatusResponse(BaseModel):
    authenticated: bool
    auth_state: AuthOAuthState | None = None
    market_state: MarketOAuthState | None = None
    retryable: bool = False
    user: dict[str, Any] | None = None
    expires_at: float | None = None
    market_web_url: str = ""


class MarketOAuthCompleteResponse(BaseModel):
    completed: bool
    authenticated: bool
    auth_state: AuthOAuthState | None = None
    market_state: MarketOAuthState | None = None
    retryable: bool = False
    user: dict[str, Any] | None = None
    message: str = ""


class MarketOAuthLogoutResponse(BaseModel):
    message: str


class MarketOAuthAccountSource(BaseModel):
    """A deliberately small availability projection for one account source."""

    status: Literal["ready", "unavailable"]


class MarketOAuthAccountProfile(BaseModel):
    display_name: str | None = None
    username: str | None = None
    avatar_url: str | None = None
    login_method: str | None = None


class MarketOAuthAccountMarket(BaseModel):
    member_days: int | None = None
    published_plugins: int | None = None
    installed_plugins: int | None = None
    total_downloads: int | None = None


class MarketOAuthAccountSummaryResponse(BaseModel):
    """Safe desktop-facing account summary.

    This intentionally excludes bearer tokens, OAuth subjects, email and
    permissions.  Community profile data is server-to-server only and must
    never make the desktop client a bearer of a Market service token.
    """

    authenticated: bool
    profile: MarketOAuthAccountProfile | None = None
    market: MarketOAuthAccountMarket | None = None
    sources: dict[str, MarketOAuthAccountSource]
    expires_at: float | None = None


# -- Endpoints --


_CATALOG_RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "cache-control",
        "etag",
        "last-modified",
        "x-request-id",
    }
)


async def _proxy_market_catalog(
    request: Request, upstream_path: str, *, query: tuple[str, ...] | None = None,
) -> Response:
    """Proxy a fixed public catalog path through the local same-origin API."""

    base_url = _normalized_base_url(MARKET_API_URL)
    if not base_url:
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Market catalog is not configured",
                "code": "market_catalog_not_configured",
            },
        )

    httpx = await ensure_httpx()
    upstream_url = f"{base_url}/api/v1{upstream_path}"
    query_string = request.url.query if query is None else urlencode([
        (name, value) for name, value in request.query_params.multi_items() if name in query
    ])
    if query_string:
        upstream_url = f"{upstream_url}?{query_string}"

    started_at = time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=False,
        ) as client:
            upstream = await client.get(upstream_url)
    except httpx.HTTPError as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-catalog] request failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _market_auth_network_failure_category(exc),
            elapsed_ms,
            _market_api_log_origin(),
        )
        return JSONResponse(
            status_code=502,
            content={
                "detail": "Market catalog is temporarily unavailable",
                "code": "market_catalog_unavailable",
            },
        )

    if 300 <= upstream.status_code < 400:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-catalog] request failed "
            "category=redirect_rejected status={} request_id={} "
            "elapsed_ms={} origin={}",
            upstream.status_code,
            _safe_market_request_id(upstream.headers.get("x-request-id")),
            elapsed_ms,
            _market_api_log_origin(),
        )
        return JSONResponse(
            status_code=502,
            content={
                "detail": "Market catalog returned an unsafe redirect",
                "code": "market_catalog_redirect_rejected",
            },
        )

    response_headers = {
        name: value
        for name, value in upstream.headers.items()
        if name.lower() in _CATALOG_RESPONSE_HEADERS
    }
    if upstream.status_code >= 400:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-catalog] request failed "
            "category={} status={} request_id={} elapsed_ms={} origin={}",
            _market_auth_http_failure_category(upstream.status_code),
            upstream.status_code,
            _safe_market_request_id(upstream.headers.get("x-request-id")),
            elapsed_ms,
            _market_api_log_origin(),
        )
    elif upstream_path.startswith("/plugins/latest-versions"):
        # The plugin manager's update check is the only caller. Success is
        # logged too so "did we even ask?" is answerable after the fact, not
        # just "why did the request fail?".
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.info(
            "[market-update-check] latest-versions query={} status={} bytes={} elapsed_ms={}",
            request.url.query,
            upstream.status_code,
            len(upstream.content),
            elapsed_ms,
        )
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


@router.get("/catalog/api/v1/plugins")
async def market_catalog_plugins(request: Request) -> Response:
    return await _proxy_market_catalog(request, "/plugins")


@router.get("/catalog/api/v1/plugins/{plugin_id}/versions")
async def market_catalog_plugin_versions(
    request: Request,
    plugin_id: str,
) -> Response:
    return await _proxy_market_catalog(
        request,
        f"/plugins/{quote(plugin_id, safe='')}/versions",
    )


@router.get("/catalog/api/v1/plugins/{plugin_id}/readme")
async def market_catalog_plugin_readme(
    request: Request,
    plugin_id: str,
) -> Response:
    """Proxy the Market's reviewed README for an in-app detail view."""

    return await _proxy_market_catalog(
        request,
        f"/plugins/{quote(plugin_id, safe='')}/readme",
    )


@router.get("/catalog/api/v1/plugins/{plugin_id}/comments")
async def market_catalog_plugin_comments(
    request: Request,
    plugin_id: str,
) -> Response:
    """Proxy the public Market comment thread for an in-app detail view.

    This intentionally exposes only the Market's read-only conversation
    endpoint. Posting and moderation continue to happen in the Market web app,
    where its authenticated session and permission checks are available.
    """

    return await _proxy_market_catalog(
        request,
        f"/plugins/{quote(plugin_id, safe='')}/comments",
    )


@router.get("/catalog/api/v1/plugins/{plugin_id}")
async def market_catalog_plugin(request: Request, plugin_id: str) -> Response:
    return await _proxy_market_catalog(
        request,
        f"/plugins/{quote(plugin_id, safe='')}",
    )


@router.get("/catalog/api/v1/zones")
async def market_catalog_zones(request: Request) -> Response:
    """Proxy the Market's public zone list; the submission form picks one from it."""

    return await _proxy_market_catalog(request, "/zones")


# -- Review submission proxy --
#
# The publish workbench drives the Market review flow (preflight, draft,
# submit, revision, workspace, withdraw) through these routes. They reuse the
# same desktop OAuth login the Market download already uses: the access token
# is attached as a server-side ``Authorization: Bearer`` header and never
# reaches the browser, exactly like ``_report_market_install_best_effort``. Every call must carry
# the bridge token (``_verify_token``, as the other ``/market`` write endpoints
# require) and come from the local plugin manager: a remote Market page paired
# through ``/token-exchange`` holds the token too, but must not act on the
# Market as this desktop's signed-in user.
_SUBMISSION_RESPONSE_HEADERS = _CATALOG_RESPONSE_HEADERS
_SUBMISSION_ID_PATTERN = re.compile(r"\A(?:[0-9]{1,19}|[0-9a-fA-F-]{8,36})\Z")
# The Market ``/mine`` query parameters; anything else (notably the bridge
# ``token``) stays local.
_SUBMISSION_MINE_QUERY_PARAMS = ("q", "status", "decision", "page", "page_size")


def _validated_submission_id(submission_id: str) -> str:
    """Accept only a numeric id or a uuid; refuse anything that could reshape the path."""
    if not _SUBMISSION_ID_PATTERN.match(submission_id):
        raise HTTPException(
            status_code=400,
            detail={"code": "market_submission_id_invalid", "message": "invalid submission id"},
        )
    return submission_id


async def _authenticated_market_token() -> dict[str, Any]:
    """Return a valid desktop OAuth token, or raise the local 409 the UI localizes.

    ``market_auth_required`` and ``market_auth_pending`` (the login has not yet
    resolved its account subject) are decided here, before anything is
    forwarded, so an unauthenticated workbench never reaches the Market with an
    empty Authorization header.
    """
    token_data = await _ensure_valid_oauth_token()
    if not token_data or not token_data.get("access_token"):
        raise HTTPException(
            status_code=409,
            detail={"code": "market_auth_required", "message": "Market login is required"},
        )
    if not _oauth_subject_is_verified(token_data):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "market_auth_pending",
                "message": "the Market login has not finished resolving the account",
            },
        )
    return token_data


async def _email_unverified_response(access_token: str) -> JSONResponse | None:
    """Return ``market_email_unverified`` when a Market 403 came from its email gate.

    ``require_verified_user`` answers 403 with a localized string, the same
    shape as the route's ownership 403s, so the text cannot tell them apart.
    That dependency runs before the route body, so for a user whose Market
    account reports ``email_verified: false`` the 403 is the email gate.
    """
    user = await _fetch_market_user(access_token)
    if user is None or user.get("email_verified") is not False:
        return None
    return JSONResponse(
        status_code=409,
        content={
            "detail": "the Market account email is not verified",
            "code": "market_email_unverified",
        },
    )


_FEEDBACK_SESSION_HEADER = "X-Market-Feedback-Session"
# Set on a successful write whose login switched mid-flight: posted, but not by the current account.
_FEEDBACK_SESSION_CHANGED_HEADER = "X-Market-Feedback-Session-Changed"


def _feedback_session(token: dict[str, Any] | None) -> str:
    if not token or not token.get("access_token") or not _oauth_subject_is_verified(token):
        return ""
    # Older saved logins may predate session_id. Their creation time survives
    # refresh; without either, fall back to the subject alone. Never key on the
    # access token: a routine refresh rotates it and would read as an account switch.
    login = token.get("session_id") or token.get("created_at") or ""
    identity = json.dumps([login, token["subject"]], separators=(",", ":"))
    return hmac.new(_BRIDGE_TOKEN.encode(), identity.encode(), "sha256").hexdigest()


def _current_feedback_session() -> str:
    return _feedback_session(_read_json_file(_OAUTH_TOKEN_FILE))


def _check_feedback_session(session: str, expected: str | None = None) -> None:
    current = _current_feedback_session()
    if not session or session != current or (expected is not None and expected != session):
        raise HTTPException(status_code=409, detail={"code": "market_feedback_session_changed"})


async def _proxy_market_authenticated(
    request: Request,
    *,
    method: str,
    upstream_path: str,
    query: tuple[str, ...] = (),
    forward_body: bool = False,
    requires_verified_email: bool = False,
    api_path: str = "/api/v1/review/submissions",
    surface: Literal["submission", "feedback"] = "submission",
) -> Response:
    """Proxy a fixed, authenticated route using the server-held Market token.

    The request carries the server-held access token; the browser only ever
    sends the bridge token, verified here. Only the ``query`` parameters named
    by the caller are forwarded. A single 401 triggers one refresh-and-retry
    (the pattern the OAuth endpoints use). An auth, network or redirect
    failure returns only a local code; so does a 403 from the Market's email
    gate when ``requires_verified_email`` names a ``require_verified_user``
    route. Any other business 4xx/5xx the Market authored is passed through
    unchanged (status + body) so the UI can localize by its ``code`` and show
    its ``detail``.
    """
    feedback = surface == "feedback"
    label = "Market feedback" if feedback else "Market submissions"
    verb = "is" if feedback else "are"
    _verify_token(
        None if feedback else request.query_params.get("token"),
        authorization=request.headers.get("authorization"),
    )
    _require_local_bridge_token_access(request)
    base_url = _normalized_base_url(MARKET_API_URL)
    if not base_url:
        return JSONResponse(
            status_code=503,
            content={
                "detail": f"{label} {verb} not configured",
                "code": f"market_{surface}_not_configured",
            },
        )

    body = await request.body() if forward_body else None
    upstream_url = f"{base_url}{api_path}{upstream_path}"
    forwarded_query = [
        (name, value) for name, value in request.query_params.multi_items() if name in query
    ]
    if forwarded_query:
        upstream_url = f"{upstream_url}?{urlencode(forwarded_query)}"

    httpx = await ensure_httpx()
    rejected_token: str | None = None
    feedback_session = request.headers.get(_FEEDBACK_SESSION_HEADER)
    if feedback and method != "GET" and not feedback_session:
        raise HTTPException(status_code=409, detail={"code": "market_feedback_session_changed"})
    started_at = time.monotonic()
    for attempt in range(2):
        token_data = await _authenticated_market_token()
        if rejected_token is not None:
            token_data = await _ensure_valid_oauth_token(force_refresh=True, rejected_access_token=rejected_token)
            if not token_data or not token_data.get("access_token"):
                break
        if feedback:
            active_session = _feedback_session(token_data)
            _check_feedback_session(active_session, feedback_session)
            feedback_session = active_session
        access_token = token_data["access_token"]
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        language = request.headers.get("accept-language")
        if language and language.isascii():
            headers["Accept-Language"] = language
        if forward_body:
            headers["Content-Type"] = "application/json"
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, connect=3.0),
                follow_redirects=False,
            ) as client:
                upstream = await client.request(
                    method, upstream_url, headers=headers, content=body
                )
        except httpx.HTTPError as exc:
            elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
            logger.warning(
                "[market-{}] request failed "
                "category={} status=unavailable request_id=unavailable "
                "elapsed_ms={} origin={}",
                surface,
                _market_auth_network_failure_category(exc),
                elapsed_ms,
                _market_api_log_origin(),
            )
            return JSONResponse(
                status_code=502,
                content={
                    "detail": f"{label} {verb} temporarily unavailable",
                    "code": f"market_{surface}_unavailable",
                },
            )

        sent_after_session_change = False
        if feedback and feedback_session and _current_feedback_session() != feedback_session:
            # The login switched while the request was in flight. A read, or a
            # write the Market refused (below 500), is stale for the new account.
            # A write the Market already applied must not be reported as failed,
            # or the UI would invite the user to post it again under the new
            # account. A 5xx may or may not have been applied: pass it through so
            # the UI treats it as uncertain rather than as a definite refusal.
            if method == "GET" or (not upstream.is_success and upstream.status_code < 500):
                raise HTTPException(status_code=409, detail={"code": "market_feedback_session_changed"})
            sent_after_session_change = upstream.is_success
            logger.info(
                "[market-{}] write {} after session change status={} request_id={} origin={}",
                surface,
                "applied" if sent_after_session_change else "uncertain",
                upstream.status_code,
                _safe_market_request_id(upstream.headers.get("x-request-id")),
                _market_api_log_origin(),
            )
        if upstream.status_code == 401:
            # A rejected credential never passes its upstream body through: the
            # first time, refresh once and retry; a second rejection means the
            # saved login is no longer usable and must be re-done.
            logger.info(
                "[market-{}] request rejected "
                "category=credential_rejected status=401 request_id={} "
                "elapsed_ms={} origin={}",
                surface,
                _safe_market_request_id(upstream.headers.get("x-request-id")),
                max(0, round((time.monotonic() - started_at) * 1000)),
                _market_api_log_origin(),
            )
            if attempt == 0:
                rejected_token = access_token
                continue
            break

        if 300 <= upstream.status_code < 400:
            logger.warning(
                "[market-{}] request failed "
                "category=redirect_rejected status={} request_id={} origin={}",
                surface,
                upstream.status_code,
                _safe_market_request_id(upstream.headers.get("x-request-id")),
                _market_api_log_origin(),
            )
            return JSONResponse(
                status_code=502,
                content={
                    "detail": f"{label} returned an unsafe redirect",
                    "code": f"market_{surface}_redirect_rejected",
                },
            )

        if upstream.status_code == 403 and requires_verified_email:
            unverified = await _email_unverified_response(access_token)
            if unverified is not None:
                logger.info(
                    "[market-{}] request rejected "
                    "category=email_unverified status=403 request_id={} origin={}",
                    surface,
                    _safe_market_request_id(upstream.headers.get("x-request-id")),
                    _market_api_log_origin(),
                )
                return unverified

        if upstream.status_code >= 400:
            elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
            logger.warning(
                "[market-{}] request failed "
                "category={} status={} request_id={} elapsed_ms={} origin={}",
                surface,
                _market_auth_http_failure_category(upstream.status_code),
                upstream.status_code,
                _safe_market_request_id(upstream.headers.get("x-request-id")),
                elapsed_ms,
                _market_api_log_origin(),
            )

        response_headers = {
            name: value
            for name, value in upstream.headers.items()
            if name.lower() in _SUBMISSION_RESPONSE_HEADERS
        }
        if feedback:
            response_headers["cache-control"] = "no-store"
            if sent_after_session_change:
                # The old session is gone; do not hand it back as current.
                response_headers[_FEEDBACK_SESSION_CHANGED_HEADER] = "1"
            elif upstream.is_success and feedback_session:
                response_headers[_FEEDBACK_SESSION_HEADER] = feedback_session
                response_headers["X-Market-Web-Url"] = MARKET_WEB_URL
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=response_headers,
        )

    # Both attempts saw a rejected credential; the login must be re-done.
    return JSONResponse(
        status_code=401,
        content={
            "detail": "Market rejected the login credential",
            "code": "market_auth_rejected",
        },
    )


@router.get("/feedback")
async def market_feedback_list(request: Request) -> Response:
    return await _proxy_market_authenticated(
        request, method="GET", api_path="/api/v1/me/plugin-feedback", upstream_path="",
        query=("kind", "status", "plugin_id", "cursor", "limit"), surface="feedback",
    )


@router.post("/feedback/mark-read")
async def market_feedback_mark_read(request: Request) -> Response:
    return await _proxy_market_authenticated(
        request, method="POST", api_path="/api/v1/me/plugin-feedback", upstream_path="/mark-read",
        forward_body=True, surface="feedback",
    )


_MarketThreadId = Annotated[int, PathParam(ge=1, le=2**31 - 1)]


async def _proxy_market_conversation(
    request: Request,
    path: str,
    *,
    query: tuple[str, ...] = (),
    message: bool = False,
) -> Response:
    if request.method == "GET" and not request.headers.get("authorization"):
        return await _proxy_market_catalog(request, path, query=query)
    try:
        return await _proxy_market_authenticated(
            request,
            method=request.method,
            api_path="/api/v1",
            upstream_path=path,
            query=query,
            forward_body=message,
            requires_verified_email=request.method == "POST",
            surface="feedback",
        )
    except HTTPException as exc:
        if (
            request.method == "GET"
            and not request.headers.get(_FEEDBACK_SESSION_HEADER)
            and isinstance(exc.detail, dict)
            and exc.detail.get("code") in {"market_auth_required", "market_auth_pending"}
        ):
            return await _proxy_market_catalog(request, path, query=query)
        raise


@router.get("/conversations/plugins/{plugin_id}/comments")
async def market_conversation_comments(request: Request, plugin_id: _MarketThreadId) -> Response:
    return await _proxy_market_conversation(
        request, f"/plugins/{plugin_id}/comments", query=("after_id", "limit"),
    )


@router.post("/conversations/plugins/{plugin_id}/comments/messages")
async def market_conversation_comment(request: Request, plugin_id: _MarketThreadId) -> Response:
    return await _proxy_market_conversation(request, f"/plugins/{plugin_id}/comments/messages", message=True)


@router.get("/conversations/plugins/{plugin_id}/issues")
async def market_conversation_issues(request: Request, plugin_id: _MarketThreadId) -> Response:
    return await _proxy_market_conversation(
        request, f"/plugins/{plugin_id}/issues", query=("before_id", "state", "limit"),
    )


@router.get("/conversations/plugins/{plugin_id}/issues/{issue_id}")
async def market_conversation_issue(
    request: Request, plugin_id: _MarketThreadId, issue_id: _MarketThreadId,
) -> Response:
    return await _proxy_market_conversation(request, f"/plugins/{plugin_id}/issues/{issue_id}")


@router.get("/conversations/plugins/{plugin_id}/issues/{issue_id}/messages")
async def market_conversation_issue_messages(
    request: Request, plugin_id: _MarketThreadId, issue_id: _MarketThreadId,
) -> Response:
    return await _proxy_market_conversation(
        request, f"/plugins/{plugin_id}/issues/{issue_id}/messages", query=("after_id", "limit"),
    )


@router.post("/conversations/plugins/{plugin_id}/issues/{issue_id}/{action}")
async def market_conversation_issue_action(
    request: Request,
    plugin_id: _MarketThreadId,
    issue_id: _MarketThreadId,
    action: Literal["messages", "close", "reopen"],
) -> Response:
    return await _proxy_market_conversation(
        request, f"/plugins/{plugin_id}/issues/{issue_id}/{action}", message=action == "messages",
    )


# At most 100 public profiles per query; this is far above their real size.
_AVATAR_QUERY_MAX_BYTES = 512 * 1024
_AVATAR_URL_MAX_LENGTH = 2048


class MarketFeedbackAvatarQuery(BaseModel):
    user_ids: list[UUID] = Field(min_length=1, max_length=100)


@router.post("/feedback/avatars")
async def market_feedback_avatars(request: Request, payload: MarketFeedbackAvatarQuery) -> JSONResponse:
    _verify_token(authorization=request.headers.get("authorization"))
    _require_local_bridge_token_access(request)
    user_ids = list(dict.fromkeys(map(str, payload.user_ids)))
    httpx = await ensure_httpx()
    try:
        base = validate_http_url(social_base_url(), name="NEKO_SOCIAL_BASE_URL")
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            async with client.stream(
                "POST", f"{base}/api/v1/public-profiles/query", json={"user_ids": user_ids}
            ) as upstream:
                upstream.raise_for_status()
                declared = upstream.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > _AVATAR_QUERY_MAX_BYTES:
                    raise ValueError("avatar query response too large")
                chunks: list[bytes] = []
                size = 0
                async for chunk in upstream.aiter_bytes(64 * 1024):
                    size += len(chunk)
                    if size > _AVATAR_QUERY_MAX_BYTES:
                        raise ValueError("avatar query response too large")
                    chunks.append(chunk)
        body = json.loads(b"".join(chunks))
    except (httpx.HTTPError, ValueError, RecursionError):
        return JSONResponse({}, status_code=502)
    profiles = body.get("profiles") if isinstance(body, dict) else None
    avatars = {}
    if isinstance(profiles, dict):
        for user_id in user_ids:
            profile = profiles.get(user_id)
            avatar = profile.get("avatar") if isinstance(profile, dict) else None
            if not isinstance(avatar, dict) or avatar.get("kind") != "image":
                continue
            url = avatar.get("url")
            if (
                isinstance(url, str)
                and url.startswith("https://")
                and len(url) <= _AVATAR_URL_MAX_LENGTH
            ):
                avatars[user_id] = url
    return JSONResponse(avatars, headers={"Cache-Control": "no-store"})


@router.get("/submissions/mine")
async def market_submission_mine(request: Request) -> Response:
    return await _proxy_market_authenticated(
        request, method="GET", upstream_path="/mine", query=_SUBMISSION_MINE_QUERY_PARAMS
    )


@router.get("/publication-requests/{plugin_id}")
async def market_publication_requests(request: Request, plugin_id: int) -> Response:
    if plugin_id < 1 or plugin_id >= 2**31:
        raise HTTPException(422, "Invalid Market plugin ID")
    return await _proxy_market_authenticated(
        request, method="GET", api_path="/api/v1/plugins",
        upstream_path=f"/{plugin_id}/versions/publication-requests",
        query=("request_id", "limit", "offset"), requires_verified_email=True,
    )


@router.post("/submissions/preflight")
async def market_submission_preflight(request: Request) -> Response:
    # The Market takes an untyped dict here, so the body is forwarded as sent.
    return await _proxy_market_authenticated(
        request,
        method="POST",
        upstream_path="/preflight",
        forward_body=True,
        requires_verified_email=True,
    )


@router.post("/submissions/repository-preview")
async def market_submission_repository_preview(request: Request) -> Response:
    return await _proxy_market_authenticated(
        request,
        method="POST",
        upstream_path="/repository-preview",
        forward_body=True,
        requires_verified_email=True,
    )


@router.post("/submissions/drafts")
async def market_submission_create_draft(request: Request) -> Response:
    return await _proxy_market_authenticated(
        request,
        method="POST",
        upstream_path="/drafts",
        forward_body=True,
        requires_verified_email=True,
    )


@router.put("/submissions/{submission_id}/draft")
async def market_submission_update_draft(request: Request, submission_id: str) -> Response:
    return await _proxy_market_authenticated(
        request,
        method="PUT",
        upstream_path=f"/{_validated_submission_id(submission_id)}/draft",
        forward_body=True,
        requires_verified_email=True,
    )


@router.post("/submissions/{submission_id}/submit")
async def market_submission_submit(request: Request, submission_id: str) -> Response:
    return await _proxy_market_authenticated(
        request,
        method="POST",
        upstream_path=f"/{_validated_submission_id(submission_id)}/submit",
        forward_body=True,
        requires_verified_email=True,
    )


@router.post("/submissions/{submission_id}/revision")
async def market_submission_create_revision(request: Request, submission_id: str) -> Response:
    return await _proxy_market_authenticated(
        request,
        method="POST",
        upstream_path=f"/{_validated_submission_id(submission_id)}/revision",
        forward_body=True,
        requires_verified_email=True,
    )


@router.get("/submissions/{submission_id}/workspace")
async def market_submission_workspace(request: Request, submission_id: str) -> Response:
    # A login-only Market route; no query parameter is forwarded.
    return await _proxy_market_authenticated(
        request,
        method="GET",
        upstream_path=f"/{_validated_submission_id(submission_id)}/workspace",
    )


@router.post("/submissions/{submission_id}/withdraw")
async def market_submission_withdraw(request: Request, submission_id: str) -> Response:
    # The Market withdraw route needs only a login, not a verified email.
    return await _proxy_market_authenticated(
        request,
        method="POST",
        upstream_path=f"/{_validated_submission_id(submission_id)}/withdraw",
        forward_body=True,
    )


@router.get("/status", response_model=MarketStatusResponse)
async def market_status():
    """Probe local-client availability.

    Token-free for quick Market-frontend detection.
    Return market_url so frontends know Market's address.
    """
    try:
        cli_service = await get_plugin_cli_service()
        plugins_result = await cli_service.list_local_plugins()
        count = plugins_result.get("count", 0)
    except Exception:
        count = 0

    return MarketStatusResponse(
        installed_count=count,
        market_url=MARKET_API_URL,
        market_web_url=MARKET_WEB_URL,
    )


# Whole-round mirror benchmarking wall-clock cap. Per-source IO timeouts multiplied by redirects do not bound
# the round; this does. Healthy measured rounds take 4.6 s, so 12 s leaves over double headroom
# while remaining below reasonable user waiting times.
# Env: NEKO_MARKET_PROXY_PROBE_TOTAL_BUDGET
from plugin.server.application.plugins._env_budgets import env_seconds

_GITHUB_PROXY_PROBE_TOTAL_BUDGET = env_seconds("NEKO_MARKET_PROXY_PROBE_TOTAL_BUDGET", 12.0)


async def _measure_github_proxy_sources() -> tuple[dict[str, object], ...]:
    """Measure the fixed proxy list with a bounded number of outbound probes."""

    httpx = await ensure_httpx()
    semaphore = asyncio.Semaphore(_GITHUB_PROXY_PROBE_CONCURRENCY)

    async def probe(source_id: str, base_url: str) -> dict[str, object]:
        started_at: float | None = None
        status_code: int | None = None
        try:
            async with semaphore:
                started_at = time.monotonic()
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(_GITHUB_PROXY_PROBE_TIMEOUT),
                    follow_redirects=True,
                    max_redirects=5,
                ) as client:
                    response = await client.head(base_url)
                    status_code = response.status_code
                    available = response.status_code < 400
        except httpx.HTTPError:
            available = False
        latency_ms = round((time.monotonic() - started_at) * 1000) if started_at else None
        return {
            "id": source_id,
            "url": base_url,
            "available": available,
            "latency_ms": latency_ms if available else None,
            "status_code": status_code,
        }

    # Add one overall round budget.
    #
    # Existing httpx.Timeout applies per IO, with follow_redirects and up to
    # 5 hops. Six slow redirect chains can therefore take tens of seconds:
    # six sources behind 5-deep 301 chains at 3 s/hop measured 37.5 s without triggering
    # any 8 s timeout. The calling frontend uses fetch without timeout.
    #
    # Keep completed measurements on budget expiry rather than discard everything; slow usable mirrors still matter.
    tasks = [
        asyncio.ensure_future(probe(source_id, base_url))
        for source_id, base_url in GITHUB_DOWNLOAD_SOURCES
    ]
    done, pending = await asyncio.wait(
        tasks, timeout=_GITHUB_PROXY_PROBE_TOTAL_BUDGET
    )
    for task in pending:
        task.cancel()
    if pending:
        # cancel() merely schedules CancelledError; tasks stop on the next loop turn.
        # Returning without awaiting leaves HTTP connections cleaning up after responses,
        # creating invisible lingering tasks (CodeRabbit).
        await asyncio.gather(*pending, return_exceptions=True)
    measured = [task.result() for task in tasks if task in done and not task.cancelled()]
    return tuple(measured)


class MarketDownloadPreferences(BaseModel):
    mode: Literal["auto", "direct", "specified"] = "auto"
    specified_source_id: str = "gh-proxy-com"
    # None (a page from before the PyPI family) keeps the saved PyPI mirror.
    specified_pypi_source_id: str | None = None
    initialize_only: bool = False

    @model_validator(mode="after")
    def _validate_preferences(self) -> "MarketDownloadPreferences":
        # A retired mirror sent by an old page maps to the default one.
        validated = validate_preferences(self.mode, self.specified_source_id, self.specified_pypi_source_id)
        self.specified_source_id = validated.specified_source_id
        if self.specified_pypi_source_id is not None:
            self.specified_pypi_source_id = validated.specified_pypi_source_id
        return self


@router.get("/download-preferences")
async def market_download_preferences(token: str = Query(...)) -> dict[str, Any]:
    _verify_token(token)
    preferences, configured = await asyncio.to_thread(load_preferences)
    return {**dataclasses.asdict(preferences), "configured": configured}


@router.put("/download-preferences")
async def update_market_download_preferences(
    payload: MarketDownloadPreferences, token: str = Query(...),
) -> dict[str, Any]:
    _verify_token(token)
    async with _DOWNLOAD_PREFERENCES_LOCK:
        # A first write (initialize_only) writes nothing over an unreadable
        # file, which still counts as configured, so it needs no refusal.
        if payload.specified_pypi_source_id is None and not payload.initialize_only:
            # The saved PyPI mirror is kept, so it has to be known: an
            # unreadable file must not have the default written over it.
            try:
                preferences, configured = await asyncio.to_thread(read_preferences)
            except OSError as exc:
                logger.warning("package download preferences unreadable, not saving: {}", exc)
                raise HTTPException(
                    status_code=503,
                    detail={"code": "download_preferences_unreadable",
                            "message": "saved download preferences cannot be read"},
                ) from exc
        else:
            preferences, configured = await asyncio.to_thread(load_preferences)
        if not (payload.initialize_only and configured):
            preferences = DownloadPreferences(
                mode=payload.mode, specified_source_id=payload.specified_source_id,
                specified_pypi_source_id=(
                    payload.specified_pypi_source_id or preferences.specified_pypi_source_id
                ),
            )
            await asyncio.to_thread(save_preferences, preferences)
    return {**dataclasses.asdict(preferences), "configured": True}


@router.post("/download-history/reset")
async def reset_market_download_history(token: str = Query(...)) -> dict[str, bool]:
    _verify_token(token)
    await reset_transfer_history()
    return {"ok": True}


class _MarketCatalogError(Exception):
    """Catalogue lookup failure; callers wrap it as HTTPException or _TaskError."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


_MARKET_CATALOG_HTTP_STATUS = {
    "market_catalog_not_configured": 503,
    "market_catalog_unavailable": 502,
    "market_release_mismatch": 409,
}


def _market_release_request_error(payload: MarketInstallRequest) -> str | None:
    """Return why ``payload`` cannot be matched to a catalogue release, if at all."""

    if not str(payload.plugin_id or "").strip() or not str(payload.version or "").strip():
        return "Market 安装需要市场插件 ID 和版本"
    channel = str(payload.channel or "").strip()
    if channel and channel not in ("stable", "beta"):
        return "Market 安装的发布通道只能是 stable 或 beta"
    return None


def _market_catalog_client() -> httpx.AsyncClient:
    httpx = load_httpx()
    return httpx.AsyncClient(
        timeout=httpx.Timeout(_MARKET_RELEASE_CHECK_TIMEOUT, connect=3.0),
        follow_redirects=False,
    )


def _select_market_release(
    releases: list[Any],
    *,
    version: str,
    channel: str | None,
    package_sha256: str | None = None,
) -> dict[str, Any] | None:
    """Pick the public, non-yanked catalog row for ``version`` / ``channel``.

    ``channel=None`` matches either channel; when the same version is
    published on both, the row carrying ``package_sha256`` wins.
    """

    candidates = [
        item
        for item in releases
        if isinstance(item, dict)
        and str(item.get("version") or "").strip() == version
        and (channel is None or str(item.get("channel") or "stable").strip() == channel)
        and not item.get("yanked_at")
    ]
    for item in candidates:
        if package_sha256 and str(item.get("package_sha256") or "").strip().lower() == package_sha256:
            return item
    return candidates[0] if candidates else None


async def _fetch_market_release(payload: MarketInstallRequest) -> dict[str, Any]:
    """Fetch the catalogue row that authorizes ``payload``.

    Shared by the builtin override preflight and the install task binding,
    so both reach the same verdict for the same catalogue response.
    """

    request_error = _market_release_request_error(payload)
    if request_error is not None:
        raise _MarketCatalogError("market_release_mismatch", request_error)
    base_url = _normalized_base_url(MARKET_API_URL)
    if not base_url:
        raise _MarketCatalogError("market_catalog_not_configured", "未配置插件市场")
    market_id = str(payload.plugin_id or "").strip()
    version = str(payload.version or "").strip()
    channel = str(payload.channel or "").strip() or None
    params = {"include_yanked": "false"}
    if channel is not None:
        params["channel"] = channel
    httpx = await ensure_httpx()
    url = f"{base_url}/api/v1/plugins/{quote(market_id, safe='')}/versions"
    unavailable = _MarketCatalogError(
        "market_catalog_unavailable", "暂时无法核对市场发布信息，请稍后重试",
    )
    try:
        # HTTPX phase timeouts alone do not bound total response time.
        async with asyncio.timeout(_MARKET_RELEASE_CHECK_TIMEOUT):
            async with _market_catalog_client() as client:
                response = await client.get(url, params=params)
                if response.status_code in (404, 422):
                    try:
                        detail = response.json().get("detail")
                    except (ValueError, AttributeError):
                        detail = None
                    # A missing route answers FastAPI's generic "Not Found";
                    # an unknown or malformed plugin ID answers with its own
                    # detail. Only the latter says the plugin is unlisted.
                    if response.status_code == 422 or (
                        isinstance(detail, str) and detail.strip() not in ("", "Not Found")
                    ):
                        raise _MarketCatalogError("market_release_mismatch", "插件未被市场公开收录")
                    logger.warning(
                        "Market catalogue route missing: status={} origin={}",
                        response.status_code,
                        base_url,
                    )
                    raise unavailable
                response.raise_for_status()
                releases = response.json()
    except (httpx.HTTPError, ValueError, TimeoutError) as exc:
        logger.warning("Market catalogue lookup failed: origin={} error={!r}", base_url, exc)
        raise unavailable from exc
    if not isinstance(releases, list):
        raise _MarketCatalogError("market_catalog_unavailable", "市场发布信息格式无效")
    release = _select_market_release(
        releases,
        version=version,
        channel=channel,
        package_sha256=payload.package_sha256,
    )
    if release is None:
        raise _MarketCatalogError("market_release_mismatch", "市场中没有有效的对应发布版本")
    return release


def _market_override_release_evidence(
    payload: MarketInstallRequest,
    release: dict[str, Any],
) -> dict[str, object]:
    """Check an override request against its catalogue row; return the evidence."""

    canonical_package_url = str(
        payload.canonical_package_url or payload.package_url or ""
    ).strip()
    mismatch = any(
        (
            str(release.get("package_url") or "").strip() != canonical_package_url,
            str(release.get("package_sha256") or "").strip().lower()
            != payload.package_sha256,
            bool(payload.payload_hash)
            and str(release.get("payload_hash") or "").strip()
            != str(payload.payload_hash or "").strip(),
            bool(payload.published_at)
            and str(release.get("created_at") or release.get("published_at") or "").strip()
            != str(payload.published_at or "").strip(),
        )
    )
    if mismatch:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "market_release_mismatch",
                "message": "builtin override request does not match the Market catalog",
            },
        )
    return {
        "plugin_market_id": str(payload.plugin_id or "").strip(),
        "version": str(payload.version or "").strip(),
        "channel": str(release.get("channel") or "stable").strip(),
        "package_url": canonical_package_url,
        "package_sha256": payload.package_sha256,
        "payload_hash": release.get("payload_hash"),
        "published_at": release.get("created_at") or release.get("published_at"),
    }


async def _fetch_authoritative_market_override_release(
    payload: MarketInstallRequest,
) -> dict[str, object]:
    try:
        release = await _fetch_market_release(payload)
    except _MarketCatalogError as exc:
        raise HTTPException(
            status_code=_MARKET_CATALOG_HTTP_STATUS[exc.code],
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return _market_override_release_evidence(payload, release)


async def _build_market_override_confirmation(
    payload: MarketInstallRequest,
) -> MarketOverrideConfirmationResponse:
    """Bind a client confirmation to the current builtin and Market artifact."""

    if payload.mode != "override_builtin":
        raise HTTPException(
            status_code=400,
            detail={
                "code": "override_confirmation_not_applicable",
                "message": "override confirmation requires mode=override_builtin",
            },
        )

    plugin_id = (payload.expected_plugin_toml_id or "").strip()
    if (
        not plugin_id
        or plugin_id in {".", ".."}
        or len(Path(plugin_id).parts) != 1
        or Path(plugin_id).name != plugin_id
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "override_source_changed",
                "message": "builtin override requires one canonical plugin id",
            },
        )

    policy = PluginCliPathPolicy.from_settings()
    target_dir = policy.user_plugins_root / plugin_id
    if target_dir.exists() or target_dir.is_symlink():
        raise HTTPException(
            status_code=409,
            detail={
                "code": "override_target_exists",
                "message": "builtin override target is no longer empty",
            },
        )

    builtin_manifest = policy.builtin_plugins_root / plugin_id / "plugin.toml"
    try:
        manifest_bytes = builtin_manifest.read_bytes()
        manifest_data = tomllib.loads(manifest_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        manifest_data = {}
        manifest_bytes = b""
    plugin_table = manifest_data.get("plugin")
    manifest_plugin_id = (
        str(plugin_table.get("id") or "").strip()
        if isinstance(plugin_table, dict)
        else ""
    )
    current_version = (
        str(plugin_table.get("version") or "").strip()
        if isinstance(plugin_table, dict)
        else ""
    )
    target_version = (payload.version or "").strip()
    if manifest_plugin_id != plugin_id or not current_version or not target_version:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "override_source_changed",
                "message": "builtin override source or version is no longer valid",
            },
        )

    authoritative_release = await _fetch_authoritative_market_override_release(payload)
    request_evidence = payload.model_dump(
        mode="json",
        exclude={"confirmation_token"},
    )
    evidence = {
        "request": request_evidence,
        "plugin_id": plugin_id,
        "current_version": current_version,
        "target_version": target_version,
        "market_release": authoritative_release,
        "builtin_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "target_dir": str(target_dir.resolve(strict=False)),
    }
    encoded = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    token = hmac.new(
        _BRIDGE_TOKEN.encode("utf-8"),
        encoded,
        hashlib.sha256,
    ).hexdigest()
    return MarketOverrideConfirmationResponse(
        plugin_id=plugin_id,
        current_version=current_version,
        target_version=target_version,
        confirmation_token=token,
        builtin_manifest_sha256=evidence["builtin_manifest_sha256"],
    )


@router.post(
    "/override-confirmation",
    response_model=MarketOverrideConfirmationResponse,
)
async def market_override_confirmation(
    payload: MarketInstallRequest,
    token: str = Query(..., description="Bridge token"),
) -> MarketOverrideConfirmationResponse:
    """Issue confirmation evidence before a builtin override is dispatched."""

    _verify_token(token)
    return await _build_market_override_confirmation(payload)


async def _build_market_manual_takeover_confirmation(
    payload: MarketInstallRequest,
) -> MarketManualTakeoverConfirmationResponse:
    """Bind Market confirmation to release, target content and manual owner."""

    if payload.mode not in {"upgrade", "reinstall"}:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "manual_takeover_confirmation_not_applicable",
                "message": "manual takeover confirmation requires a replacement mode",
            },
        )
    plugin_id = (payload.expected_plugin_toml_id or "").strip()
    manager = get_install_source_manager()
    if manager is None or bool(getattr(manager, "is_degraded", False)):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "install_source_read_only",
                "message": "manual takeover requires a writable install-source lock",
            },
        )
    entry = _find_active_user_entry(manager, plugin_id)
    if not is_manual_takeover_entry(entry):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "manual_takeover_source_changed",
                "message": "the target is no longer the confirmed manual plugin",
            },
        )
    assert entry is not None
    policy = PluginCliPathPolicy.from_settings()
    target_dir = (policy.user_plugins_root / entry.directory_name).resolve()
    if PluginDirectoryScanner._load_plugin_id(target_dir) != entry.plugin_id:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "manual_takeover_source_changed",
                "message": "manual plugin identity no longer matches its ownership entry",
            },
        )
    try:
        snapshot_sha256 = await asyncio.to_thread(
            manual_takeover_snapshot_sha256,
            entry=entry,
            target_dir=target_dir,
        )
        manifest = tomllib.loads((target_dir / "plugin.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "manual_takeover_source_changed",
                "message": "manual plugin content cannot be confirmed",
            },
        ) from exc
    plugin_table = manifest.get("plugin")
    current_version_obj = (
        plugin_table.get("version")
        if isinstance(plugin_table, dict)
        else manifest.get("version")
    )
    current_version = (
        current_version_obj.strip()
        if isinstance(current_version_obj, str)
        else ""
    )
    authoritative_release = await _fetch_authoritative_market_override_release(payload)
    request_evidence = payload.model_dump(
        mode="json",
        exclude={
            "confirmation_token",
            "verified_builtin_manifest_sha256",
            "verified_manual_snapshot_sha256",
        },
    )
    evidence = {
        "request": request_evidence,
        "plugin_id": entry.plugin_id,
        "target_dir": str(target_dir),
        "manual_snapshot_sha256": snapshot_sha256,
        "market_release": authoritative_release,
    }
    encoded = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    token = hmac.new(
        _BRIDGE_TOKEN.encode("utf-8"),
        encoded,
        hashlib.sha256,
    ).hexdigest()
    return MarketManualTakeoverConfirmationResponse(
        plugin_id=entry.plugin_id,
        current_version=current_version,
        target_version=(payload.version or "").strip(),
        confirmation_token=token,
        manual_snapshot_sha256=snapshot_sha256,
    )


@router.post(
    "/takeover-confirmation",
    response_model=MarketManualTakeoverConfirmationResponse,
)
async def market_manual_takeover_confirmation(
    payload: MarketInstallRequest,
    token: str = Query(..., description="Bridge token"),
) -> MarketManualTakeoverConfirmationResponse:
    """Issue confirmation evidence before Market replaces a manual plugin."""

    _verify_token(token)
    return await _build_market_manual_takeover_confirmation(payload)


@router.post("/install", response_model=MarketInstallResponse)
async def market_install(
    payload: MarketInstallRequest,
    token: str = Query(..., description="Bridge token"),
):
    """Trigger plugin installation from Market.

    Download package, validate SHA256, call install_package, then return task ID.
    Installation is asynchronous; frontends poll /market/tasks/{task_id}.

    v2 design section 3.4.2 selects install/upgrade/reinstall by mode.
    For upgrade/reinstall, the bridge coordinates stop, rename old directory, unpack,
    record, and start, reversing rollback steps on failure.
    """
    _verify_token(token)
    request_error = _market_release_request_error(payload)
    if request_error is not None:
        raise HTTPException(
            status_code=400,
            detail={"code": "market_release_mismatch", "message": request_error},
        )
    # ``exclude=True`` affects serialization only; Pydantic still accepts these
    # fields from request bodies. Strip all caller-provided server evidence and
    # add back only values verified during this request.
    task_payload = payload.model_copy(
        update={
            "verified_builtin_manifest_sha256": None,
            "verified_manual_snapshot_sha256": None,
        }
    )

    if payload.mode == "override_builtin":
        supplied_token = (payload.confirmation_token or "").strip()
        if not supplied_token:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "override_confirmation_required",
                    "message": "confirm the current builtin override plan before install",
                },
            )
        rebuilt = await _build_market_override_confirmation(payload)
        if not secrets.compare_digest(
            supplied_token,
            rebuilt.confirmation_token,
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "override_confirmation_changed",
                    "message": "builtin or Market package changed after confirmation",
                },
            )
        task_payload = task_payload.model_copy(
            update={
                "verified_builtin_manifest_sha256": rebuilt.builtin_manifest_sha256,
            }
        )

    # Replacement requires one exact active user candidate. A manual
    # candidate is accepted only with confirmation bound to its current
    # ownership and replaceable content snapshot.
    if payload.mode in ("upgrade", "reinstall"):
        mgr = get_install_source_manager()
        expected_plugin_id = payload.expected_plugin_toml_id or payload.plugin_id or ""
        entry = _find_active_user_entry(mgr, expected_plugin_id) if mgr is not None else None
        if entry is None:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "plugin_not_installed_for_upgrade",
                    "message": (
                        f"plugin {expected_plugin_id!r} has no active market lock "
                        "entry; cannot upgrade / reinstall"
                    ),
                },
            )
        if is_manual_takeover_entry(entry):
            supplied_token = (payload.confirmation_token or "").strip()
            if not supplied_token:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "manual_takeover_confirmation_required",
                        "message": "confirm ownership transfer before replacing the manual plugin",
                    },
                )
            rebuilt = await _build_market_manual_takeover_confirmation(payload)
            if not secrets.compare_digest(
                supplied_token,
                rebuilt.confirmation_token,
            ):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "manual_takeover_plan_changed",
                        "message": "manual plugin or Market package changed after confirmation",
                    },
                )
            task_payload = task_payload.model_copy(
                update={
                    "verified_manual_snapshot_sha256": rebuilt.manual_snapshot_sha256,
                }
            )
        elif getattr(entry, "channel", "market") != "market":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "plugin_replacement_source_unsupported",
                    "message": "only Market or confirmed manual plugins can be replaced",
                },
            )

    _cleanup_tasks()
    task_id = secrets.token_urlsafe(16)
    _tasks[task_id] = {
        "task_id": task_id,
        "status": "pending",
        "stage": "pending",
        "progress": 0.0,
        "message": "任务已创建",
        "downloaded_bytes": 0,
        "total_bytes": None,
        "result": None,
        "error": None,
        "error_code": None,
        "created_at": time.time(),
        "completed_at": None,
        "rollback": None,
        "cancel_requested": False,
    }

    # Run installation asynchronously.
    _task_workers[task_id] = asyncio.create_task(
        _execute_install(task_id, task_payload),
        name=f"market-install-{task_id}",
    )

    return MarketInstallResponse(
        task_id=task_id,
        status="pending",
        message="安装任务已创建，正在下载包...",
    )


@router.get("/tasks/{task_id}", response_model=MarketTaskStatus)
async def market_task_status(
    task_id: str,
    token: str = Query(..., description="Bridge token"),
):
    """Query install-task progress."""
    _verify_token(token)
    _cleanup_tasks()

    task = _tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    return MarketTaskStatus(**task)


@router.post("/tasks/{task_id}/cancel", response_model=MarketTaskStatus)
async def cancel_market_install_task(
    task_id: str,
    token: str = Query(..., description="Bridge token"),
):
    """Request cancellation before the task begins writing plugin files.

    Downloading and verification cooperate with this flag. Once a task has
    entered a write stage — ``install`` for a fresh install, ``replace`` for the
    shared replacement transaction that owns stop/backup/deploy/restart —
    cancelling is rejected so no half-written plugin is left behind.
    """
    _verify_token(token)
    _cleanup_tasks()

    task = _tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("status") in {"completed", "failed", "canceled"}:
        raise HTTPException(status_code=409, detail="安装任务已结束")
    if task.get("stage") in {"install", "replace", "rollback", "completed"}:
        raise HTTPException(status_code=409, detail="安装已进入写入阶段，无法安全取消")

    task["cancel_requested"] = True
    task["message"] = "正在取消安装..."
    return MarketTaskStatus(**task)


@router.get("/installed", response_model=MarketInstalledResponse)
async def market_installed(
    token: str = Query(..., description="Bridge token"),
):
    """List locally installed plugins.

    v2 design section 3.5 projects channel="market" lock entries as
    latest_install_source, exposing version/channel/sha256/payload_hash without
    extra requests for upgrade/yank decisions.
    """
    _verify_token(token)

    try:
        # Fetch the complete lock index once.
        mgr = get_install_source_manager()
        if mgr is not None:
            await asyncio.to_thread(mgr.load)
        snapshot = mgr.snapshot() if mgr is not None else None
        entries_by_pid: dict[str, LockEntry] = {}
        entries_by_dir: dict[tuple[str, str], LockEntry] = {}
        if snapshot is not None:
            entries_by_pid = {
                e.plugin_id: e
                for e in snapshot.entries
                if not e.removed and e.plugin_id
            }
            entries_by_dir = {
                (e.root_id, e.directory_name): e
                for e in snapshot.entries
                if not e.removed and e.root_id and e.directory_name
            }

        discovered: dict[
            str,
            dict[str, list[tuple[Path, str, LockEntry | None]]],
        ] = {}
        path_policy = PluginCliPathPolicy.from_settings()
        for root in _plugin_config_roots():
            if not root.is_dir():
                continue
            root_kind = "builtin" if root.resolve() == path_policy.builtin_plugins_root.resolve() else "user"
            for manifest in sorted(root.glob("*/plugin.toml")):
                if not manifest.is_file():
                    continue
                plugin_dir = manifest.parent
                if plugin_dir.name.startswith("."):
                    continue
                manifest_plugin_id, version = _read_plugin_toml_metadata(manifest)
                plugin_id = manifest_plugin_id or plugin_dir.name
                entry: LockEntry | None = None
                if mgr is not None:
                    try:
                        root_id, directory_name = classify_plugin_path(
                            plugin_dir,
                            builtin_root=mgr.builtin_root,
                            user_root=mgr.user_root,
                        )
                        entry = entries_by_dir.get((root_id, directory_name))
                    except (InstallSourceError, ValueError):
                        entry = None
                if entry is None:
                    pid_entry = entries_by_pid.get(plugin_id)
                    if (
                        pid_entry is not None
                        and pid_entry.directory_name == plugin_dir.name
                    ):
                        entry = pid_entry

                discovered.setdefault(plugin_id, {}).setdefault(root_kind, []).append(
                    (plugin_dir, version, entry)
                )

        installed_by_pid: dict[str, MarketInstalledPlugin] = {}
        for plugin_id, sources in discovered.items():
            builtin_candidates = sources.get("builtin", [])
            user_candidates = sources.get("user", [])
            builtin = next(
                (candidate for candidate in builtin_candidates if candidate[0].name == plugin_id),
                builtin_candidates[0] if builtin_candidates else None,
            )
            canonical_user = next(
                (candidate for candidate in user_candidates if candidate[0].name == plugin_id),
                None,
            )
            # Only the canonical cross-root pair may form a user override.
            # Any noncanonical builtin or user directory remains a real ID
            # conflict, matching registry_service._select_effective_records.
            if builtin is None:
                user = user_candidates[0] if user_candidates else None
            elif builtin[0].name == plugin_id:
                user = canonical_user
            else:
                user = None
            effective = user or builtin
            if effective is None:  # pragma: no cover - discovered always contains one source
                continue
            plugin_dir, effective_version, entry = effective
            projected_source = _project_market_source_detail(entry if user is not None else None)
            is_market_installed = projected_source is not None
            if is_market_installed:
                effective_source: Literal[
                    "builtin", "market", "manual", "imported", "unknown"
                ] = "market"
            elif user is None:
                effective_source = "builtin"
            elif is_manual_takeover_entry(entry):
                effective_source = "manual"
            elif (
                entry is not None
                and not entry.removed
                and entry.root_id == "user"
                and entry.channel == "imported"
            ):
                effective_source = "imported"
            else:
                # A discovered user directory without an exact active source
                # row must stay visibly blocked; it is not safe to advertise
                # the ownership-transfer action reserved for manual entries.
                effective_source = "unknown"
            installed_by_pid[plugin_id] = MarketInstalledPlugin(
                plugin_id=plugin_id,
                path=str(plugin_dir),
                effective_source=effective_source,
                effective_version=effective_version,
                market_installed=is_market_installed,
                builtin_version=builtin[1] if builtin is not None else "",
                latest_market_version=(
                    str(projected_source.get("version") or "") if projected_source is not None else ""
                ),
                latest_install_source=projected_source,
            )
        installed = list(installed_by_pid.values())
        return MarketInstalledResponse(installed=installed, count=len(installed))
    except Exception as exc:
        logger.warning("Failed to list installed plugins: {}", exc)
        raise HTTPException(
            status_code=500,
            detail="market_installed_enumeration_failed",
        ) from exc


def _project_market_source_detail(
    entry: LockEntry | None,
) -> dict[str, Any] | None:
    """Project a LockEntry's market source_detail to the API view (design §3.5).

    Returns None for entries that are missing, soft-removed, non-market,
    or carry a non-market source_detail (defensive — should not happen
    after parser validation but keeps the projection total).
    """

    if entry is None or entry.removed or entry.channel != "market":
        return None
    detail = entry.source_detail
    if not isinstance(detail, SourceDetailMarket):
        return None
    return {
        "plugin_market_id": detail.plugin_market_id,
        "channel": detail.channel,
        "version": detail.version,
        "package_sha256": detail.package_sha256,
        "payload_hash": detail.payload_hash,
        "package_url": detail.package_url,
        "published_at": detail.published_at,
    }


@router.post("/token-exchange", response_model=MarketTokenExchangeResponse)
async def market_token_exchange(payload: MarketTokenExchangeRequest):
    """Exchange one-time codes for bridge tokens.

    Flow:
    1. N.E.K.O generates codes and passes them to browsers via neko://.
    2. Market calls this endpoint with the code to obtain bridge_token.
    3. Subsequent requests use bridge_token.

    This endpoint requires no token because it issues one.
    """
    if not _consume_one_time_code(payload.one_time_code):
        raise HTTPException(status_code=403, detail="无效的一次性码")

    return MarketTokenExchangeResponse(
        bridge_token=_BRIDGE_TOKEN,
        expires_in=None,
    )


@router.get("/bridge-token", response_model=MarketBridgeTokenResponse)
async def market_bridge_token(request: Request):
    """Provide bridge tokens to same-origin plugin-manager frontends.

    The same FastAPI process hosts plugin-manager and /market/*, requiring
    no one-time-code pairing. Allow only 127.0.0.1/localhost origins to prevent
    external pages obtaining tokens.
    """
    _require_local_bridge_token_access(request)

    return MarketBridgeTokenResponse(bridge_token=_BRIDGE_TOKEN, port=_main_server_port())


@router.post("/pair-code", response_model=MarketPairCodeResponse)
async def market_pair_code(request: Request):
    """Issue a short-lived code the local manager passes to a remote Market page.

    The page exchanges it at ``/token-exchange``. Same local-only gate as
    ``/bridge-token``; the returned port is Main's (see the response model).
    """
    _require_local_bridge_token_access(request)
    return MarketPairCodeResponse(one_time_code=_issue_one_time_code(), port=_main_server_port())


@router.post("/oauth/start", response_model=MarketOAuthStartResponse)
async def market_oauth_start(
    request: Request,
    token: str | None = Query(
        None,
        description="(legacy) Bridge token; prefer Authorization: Bearer header",
    ),
    authorization: str | None = Header(None),
):
    """Start N.E.K.O -> Auth OAuth login.

    Local services generate PKCE verifier/challenge, storing verifiers only locally.
    Frontends receive authorization URLs only, keeping exchangeable secrets out of browser state.
    """
    _verify_token(token, authorization=authorization)
    if not NEKO_AUTH_URL or not MARKET_API_URL:
        raise HTTPException(status_code=400, detail="Auth URL 或 Market API URL 未配置")

    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = _pkce_s256_challenge(code_verifier)
    expires_at = time.time() + _OAUTH_SESSION_TTL_SECONDS
    redirect_uri = _oauth_redirect_uri_for_request(request)

    await asyncio.to_thread(
        _start_oauth_session_sync,
        {
            "state": state,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "created_at": time.time(),
            "expires_at": expires_at,
            "auth_url": _normalized_base_url(NEKO_AUTH_URL),
            "issuer": _auth_issuer(),
            "client_id": _OAUTH_CLIENT_ID,
            "market_api_url": _normalized_base_url(MARKET_API_URL),
        },
    )

    query = urlencode({
        "client_id": _OAUTH_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "response_type": "code",
        "scope": _OAUTH_SCOPE,
    })
    auth_url = f"{NEKO_AUTH_URL.rstrip('/')}/oauth2/auth?{query}"
    return MarketOAuthStartResponse(auth_url=auth_url, state=state)


# Subtags that mark a Chinese tag as Traditional. Matched against the tag's
# own subtags (set intersection), not as a substring of the whole tag, so a
# non-language subtag can never drag a Simplified tag over. Same membership as
# plugin_install.py and application/plugins/ui_query_service.py — one shared
# notion of "Traditional", not a fourth.
_ZH_HANT_SUBTAGS = frozenset({"tw", "hk", "mo", "hant"})


# Callback-page copy, keyed by whatever ``_preferred_oauth_callback_locale``
# can return. The lookup at the use site is a hard subscript on purpose (a
# missing key should fail loudly in tests, not silently serve the wrong
# language), so these two must stay in lockstep — hence a module constant a
# test can assert against rather than a dict literal inline in the handler.
_OAUTH_CALLBACK_COPY: dict[str, dict[str, str]] = {
    "zh-CN": {
        "title": "N.E.K.O 浏览器授权已返回",
        "heading": "浏览器授权已返回",
        "body": "请回到 N.E.K.O 插件管理器，客户端正在确认 Auth 与 Market 账号状态。",
        "close": "这个页面现在可以关闭。",
    },
    "zh-TW": {
        "title": "N.E.K.O 瀏覽器授權已返回",
        "heading": "瀏覽器授權已返回",
        "body": "請回到 N.E.K.O 外掛管理器，用戶端正在確認 Auth 與 Market 帳號狀態。",
        "close": "這個頁面現在可以關閉。",
    },
    "en": {
        "title": "N.E.K.O browser authorization returned",
        "heading": "Browser authorization returned",
        "body": "Return to the N.E.K.O plugin manager while it confirms your Auth and Market account status.",
        "close": "You can close this page now.",
    },
    "ja": {
        "title": "N.E.K.O ブラウザー認証が戻りました",
        "heading": "ブラウザー認証が戻りました",
        "body": "N.E.K.O プラグインマネージャーに戻ってください。Auth と Market のアカウント状態を確認しています。",
        "close": "このページは閉じてもかまいません。",
    },
}


def _preferred_oauth_callback_locale(accept_language: str) -> str:
    """Select the highest-priority supported callback locale."""

    supported = {"zh": "zh-CN", "ja": "ja", "en": "en", "*": "en"}
    candidates: list[tuple[float, int, str]] = []
    for index, raw_entry in enumerate(accept_language.lower().split(",")):
        parts = [part.strip() for part in raw_entry.split(";")]
        tag = parts[0]
        if not tag:
            continue
        quality = 1.0
        for parameter in parts[1:]:
            key, separator, value = parameter.partition("=")
            if separator and key.strip() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = 0.0
                break
        primary_tag = tag.split("-", 1)[0]
        locale = supported.get(primary_tag)
        # accept_language was lower()ed as a whole above, so subtags compare
        # lowercase. Looking at the primary tag alone would serve zh-TW / zh-HK
        # a Simplified page.
        if locale == "zh-CN" and _ZH_HANT_SUBTAGS & set(tag.split("-")[1:]):
            locale = "zh-TW"
        if locale is None or not 0.0 < quality <= 1.0:
            continue
        candidates.append((-quality, index, locale))
    if not candidates:
        return "en"
    candidates.sort()
    return candidates[0][2]


@router.get("/oauth/callback", response_class=HTMLResponse)
async def market_oauth_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
):
    """Browser loopback callback for Market OAuth.

    Linux desktop environments often do not have the custom ``neko://`` scheme
    registered, causing xdg-open/KIO to treat the callback as an unreadable
    file URL. A loopback redirect mirrors the pattern used by desktop apps such
    as VS Code and lets the already-running local server receive the code.
    """
    outcome = await asyncio.to_thread(_commit_oauth_callback_sync, code, state)
    if outcome == "not_started":
        raise HTTPException(status_code=400, detail="OAuth 登录尚未开始")
    if outcome == "expired":
        raise HTTPException(status_code=400, detail="OAuth 登录已过期，请重新登录")
    if outcome == "state_mismatch":
        raise HTTPException(status_code=400, detail="OAuth state 校验失败")
    locale = _preferred_oauth_callback_locale(
        request.headers.get("accept-language", "")
    )
    copy = _OAUTH_CALLBACK_COPY[locale]
    return HTMLResponse(
        f"""
        <!doctype html>
        <html lang="{locale}">
          <head>
            <meta charset="utf-8" />
            <title>{copy["title"]}</title>
            <style>
              body {{
                font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
                background: #0f0f1a;
                color: #f8fafc;
                display: grid;
                min-height: 100vh;
                place-items: center;
                margin: 0;
              }}
              main {{
                max-width: 520px;
                padding: 32px;
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 18px;
                background: rgba(26, 26, 46, 0.92);
                text-align: center;
              }}
              p {{ color: #cbd5e1; line-height: 1.7; }}
            </style>
          </head>
          <body>
            <main>
              <h1>{copy["heading"]}</h1>
              <p>{copy["body"]}</p>
              <p>{copy["close"]}</p>
            </main>
          </body>
        </html>
        """,
        status_code=200,
    )


@router.get("/oauth/status", response_model=MarketOAuthStatusResponse)
async def market_oauth_status(
    token: str | None = Query(
        None,
        description="(legacy) Bridge token; prefer Authorization: Bearer header",
    ),
    authorization: str | None = Header(None),
):
    """Return locally persisted Auth state and verify against Market resource APIs."""
    _verify_token(token, authorization=authorization)
    token_data = await _ensure_valid_oauth_token()
    if not token_data:
        return MarketOAuthStatusResponse(
            authenticated=False,
            market_web_url=MARKET_WEB_URL,
        )
    token_snapshot = dict(token_data)

    if not _oauth_subject_is_verified(token_data):
        access_token = token_data.get("access_token")
        try:
            auth_user = await _fetch_auth_userinfo(access_token)
        except _OAuthAccessTokenRejected:
            token_data = await _ensure_valid_oauth_token(
                force_refresh=True,
                rejected_access_token=(
                    access_token if isinstance(access_token, str) else None
                ),
            )
            if not token_data:
                _clear_account_summary_cache()
                return MarketOAuthStatusResponse(
                    authenticated=False,
                    market_web_url=MARKET_WEB_URL,
                )
            token_snapshot = dict(token_data)
            try:
                auth_user = await _fetch_auth_userinfo(token_data.get("access_token"))
            except _OAuthAccessTokenRejected:
                logger.info(
                    "Refreshed Auth access token was rejected while resolving subject"
                )
                if await asyncio.to_thread(_unlink_oauth_token_if_matches, token_snapshot):
                    _clear_account_summary_cache()
                return MarketOAuthStatusResponse(
                    authenticated=False,
                    market_web_url=MARKET_WEB_URL,
                )
        subject = _extract_auth_subject(auth_user)
        if not await asyncio.to_thread(_oauth_token_snapshot_matches, token_snapshot):
            return await asyncio.to_thread(_oauth_status_after_cas_conflict, token_snapshot)
        if subject:
            token_data["subject"] = subject
            token_data["subject_pending"] = False
            token_data["auth_state"] = "ready"
            token_data["updated_at"] = time.time()
            if not await asyncio.to_thread(
                _write_oauth_token_if_matches, token_snapshot, token_data
            ):
                return await asyncio.to_thread(_oauth_status_after_cas_conflict, token_snapshot)
            token_snapshot = dict(token_data)
        else:
            token_data["subject"] = None
            token_data["subject_pending"] = True
            token_data["auth_state"] = "pending"
            token_data["updated_at"] = time.time()
            if not await asyncio.to_thread(
                _write_oauth_token_if_matches, token_snapshot, token_data
            ):
                return await asyncio.to_thread(_oauth_status_after_cas_conflict, token_snapshot)
            return MarketOAuthStatusResponse(
                authenticated=False,
                auth_state="pending",
                retryable=True,
                expires_at=token_data.get("expires_at"),
                market_web_url=MARKET_WEB_URL,
            )

    cached_user = _fresh_cached_market_user(token_data)
    if cached_user is not None:
        return MarketOAuthStatusResponse(
            authenticated=True,
            auth_state="ready",
            market_state="ready",
            user=cached_user,
            expires_at=token_data.get("expires_at"),
            market_web_url=MARKET_WEB_URL,
        )

    market_probe = await _probe_market_user(token_data.get("access_token"))
    if market_probe.state == "token_rejected" and token_data.get("refresh_token"):
        rejected_access_token = token_data.get("access_token")
        token_data = await _ensure_valid_oauth_token(
            force_refresh=True,
            rejected_access_token=(
                rejected_access_token
                if isinstance(rejected_access_token, str)
                else None
            ),
        )
        if not token_data:
            _clear_account_summary_cache()
            return MarketOAuthStatusResponse(
                authenticated=False,
                market_web_url=MARKET_WEB_URL,
            )
        token_snapshot = dict(token_data)
        market_probe = await _probe_market_user(token_data.get("access_token"))
    token_data["market_state"] = market_probe.state
    if market_probe.user is not None:
        token_data["user"] = market_probe.user
        token_data["market_api_url_last_verified"] = _normalized_base_url(MARKET_API_URL)
        token_data["market_user_verified_at"] = time.time()
    token_data["auth_state"] = "ready"
    token_data["updated_at"] = time.time()
    if not await asyncio.to_thread(
        _write_oauth_token_if_matches, token_snapshot, token_data
    ):
        return await asyncio.to_thread(_oauth_status_after_cas_conflict, token_snapshot)

    return MarketOAuthStatusResponse(
        authenticated=True,
        auth_state="ready",
        market_state=market_probe.state,
        retryable=market_probe.retryable,
        user=market_probe.user or token_data.get("user"),
        expires_at=token_data.get("expires_at"),
        market_web_url=MARKET_WEB_URL,
    )


@router.get("/oauth/account-summary", response_model=MarketOAuthAccountSummaryResponse)
async def market_oauth_account_summary(
    token: str | None = Query(
        None,
        description="(legacy) Bridge token; prefer Authorization: Bearer header",
    ),
    authorization: str | None = Header(None),
):
    """Return the local desktop's safe, short-lived account projection.

    The bridge owns OAuth refresh and all remote calls.  The UI only receives
    a display projection, never a reusable Auth or Market credential.
    """

    _verify_token(token, authorization=authorization)
    token_data = await _ensure_valid_oauth_token()
    if not token_data:
        return _unauthenticated_account_summary()
    if not _oauth_subject_is_verified(token_data):
        return _unauthenticated_account_summary()
    token_snapshot = dict(token_data)

    cache_key = _account_summary_cache_key(token_data)
    cached = _fresh_account_summary(cache_key)
    if cached is not None:
        return MarketOAuthAccountSummaryResponse.model_validate(cached)

    async with _ACCOUNT_SUMMARY_LOCK:
        if not await asyncio.to_thread(_oauth_token_snapshot_matches, token_snapshot):
            return await asyncio.to_thread(
                _account_summary_for_invalidated_snapshot, token_snapshot
            )
        cached = _fresh_account_summary(cache_key)
        if cached is not None:
            return MarketOAuthAccountSummaryResponse.model_validate(cached)

        access_token = token_data.get("access_token")
        try:
            auth_user, market_user = await asyncio.gather(
                _fetch_auth_userinfo(access_token),
                _fetch_current_market_user(token_data),
            )
        except _OAuthAccessTokenRejected:
            token_data = await _ensure_valid_oauth_token(
                force_refresh=True,
                rejected_access_token=(
                    access_token if isinstance(access_token, str) else None
                ),
            )
            if not token_data:
                _clear_account_summary_cache()
                return _unauthenticated_account_summary()

            token_snapshot = dict(token_data)
            access_token = token_data.get("access_token")
            try:
                auth_user, market_user = await asyncio.gather(
                    _fetch_auth_userinfo(access_token),
                    _fetch_current_market_user(token_data),
                )
            except _OAuthAccessTokenRejected:
                logger.info("Refreshed Auth access token was rejected by userinfo")
                if await asyncio.to_thread(_unlink_oauth_token_if_matches, token_snapshot):
                    _clear_account_summary_cache()
                return _unauthenticated_account_summary()

            cache_key = _account_summary_cache_key(token_data)
        summary = _build_account_summary(token_data, auth_user, market_user)
        if not await asyncio.to_thread(
            _store_account_summary_if_snapshot_matches_sync,
            token_snapshot,
            cache_key,
            summary,
        ):
            return await asyncio.to_thread(
                _account_summary_for_invalidated_snapshot, token_snapshot
            )
        return summary


@router.post("/oauth/complete", response_model=MarketOAuthCompleteResponse)
async def market_oauth_complete(
    token: str | None = Query(
        None,
        description="(legacy) Bridge token; prefer Authorization: Bearer header",
    ),
    authorization: str | None = Header(None),
):
    """Consume browser-callback authorization codes and exchange for Auth tokens."""
    _verify_token(token, authorization=authorization)

    input_status, pending, callback = await asyncio.to_thread(
        _read_oauth_complete_inputs_sync
    )
    if input_status == "not_started":
        return MarketOAuthCompleteResponse(
            completed=False,
            authenticated=False,
            message="OAuth 登录尚未开始",
        )
    if input_status == "expired":
        raise HTTPException(status_code=400, detail="OAuth 登录已过期，请重新登录")
    if input_status == "waiting":
        return MarketOAuthCompleteResponse(
            completed=False,
            authenticated=False,
            message="等待浏览器授权回调",
        )
    if input_status == "state_mismatch":
        raise HTTPException(status_code=400, detail="OAuth state 校验失败")

    assert pending is not None and callback is not None
    state = str(callback.get("state") or "")
    code = str(callback.get("code") or "")
    code_verifier = str(pending.get("code_verifier") or "")
    if not code or not code_verifier:
        raise HTTPException(status_code=400, detail="OAuth 回调数据不完整")

    redirect_uri = str(pending.get("redirect_uri") or _oauth_default_redirect_uri())
    token_payload = await _exchange_oauth_code(code, code_verifier, redirect_uri)
    await _require_active_oauth_session(state, token_payload)
    access_token = token_payload.get("access_token")
    try:
        auth_user = await _fetch_auth_userinfo(access_token)
    except _OAuthAccessTokenRejected as exc:
        rejected_active = await asyncio.to_thread(
            _reject_active_oauth_session_sync, state
        )
        await _revoke_oauth_token_best_effort(token_payload)
        if not rejected_active:
            raise HTTPException(status_code=409, detail="oauth_session_cancelled") from exc
        raise HTTPException(status_code=401, detail="auth_token_rejected") from exc
    subject = _extract_auth_subject(auth_user)

    if subject:
        market_probe = await _probe_market_user(access_token)
        user = market_probe.user
        market_state = market_probe.state
        retryable = market_probe.retryable
        auth_state: AuthOAuthState = "ready"
    else:
        user = None
        market_state = None
        retryable = True
        auth_state = "pending"
    expires_in = int(token_payload.get("expires_in") or 3600)
    now = time.time()
    stored = {
        "access_token": access_token,
        "refresh_token": token_payload.get("refresh_token"),
        "token_type": token_payload.get("token_type", "bearer"),
        "scope": token_payload.get("scope", _OAUTH_SCOPE),
        "expires_at": now + expires_in,
        "auth_url": _normalized_base_url(NEKO_AUTH_URL),
        "issuer": _auth_issuer(),
        "subject": subject,
        "subject_pending": subject is None,
        "auth_state": auth_state,
        "session_id": state,
        "client_id": _OAUTH_CLIENT_ID,
        "refresh_generation": 0,
        "state_revision": 0,
        "market_api_url": _normalized_base_url(MARKET_API_URL),
        "market_state": market_state,
        "user": user,
        "created_at": now,
        "updated_at": now,
    }
    if market_state == "ready":
        stored["market_api_url_last_verified"] = _normalized_base_url(MARKET_API_URL)
        stored["market_user_verified_at"] = now
    committed = await asyncio.to_thread(
        _commit_completed_oauth_session_sync, state, stored
    )
    if not committed:
        await _revoke_oauth_token_best_effort(token_payload)
        raise HTTPException(status_code=409, detail="oauth_session_cancelled")

    return MarketOAuthCompleteResponse(
        completed=True,
        authenticated=auth_state == "ready",
        auth_state=auth_state,
        market_state=market_state,
        retryable=retryable,
        user=user,
        message=(
            _market_oauth_state_message(market_state)
            if market_state is not None
            else "auth_login_pending"
        ),
    )


@router.post("/oauth/logout", response_model=MarketOAuthLogoutResponse)
async def market_oauth_logout(
    token: str | None = Query(
        None,
        description="(legacy) Bridge token; prefer Authorization: Bearer header",
    ),
    authorization: str | None = Header(None),
):
    """Clear local Auth OAuth tokens; revoke failures must not prevent local logout."""
    _verify_token(token, authorization=authorization)
    token_data = await asyncio.to_thread(_logout_oauth_sync)
    if token_data:
        await _revoke_oauth_token_best_effort(token_data)
    return MarketOAuthLogoutResponse(message="已退出 Auth 登录")


# -- Internal implementation --


def _verify_token(
    token: str | None = None,
    *,
    authorization: str | None = None,
) -> None:
    """Verify bridge tokens.

    Phase 3 dual-accept window (PR #1480 review-fix bug 1.6): the
    bridge token is accepted from EITHER the legacy ``?token=...``
    query parameter OR an ``Authorization: Bearer <token>`` HTTP
    header, with the header winning when both are present. Currently
    used only by the four ``/market/oauth/*`` endpoints; the rest of
    the bridge surface still uses the positional-query path.

    Why dual-accept (vs. flipping to header-only):

    * Old plugin-manager bundles still in the field send ``?token=``;
      cutting them over before the frontend ships in the same release
      would 403 every login they attempt during the upgrade window.
    * The header path is preferred and we want new code to use it,
      so when both are present (which should not happen in normal
      traffic) we lock to ``Authorization`` to avoid silently
      tolerating leaked query-string tokens.

    The header MUST be of the form ``Bearer <token>`` (case-insensitive
    on the ``Bearer`` keyword); anything else falls through to the
    query parameter as if no header had been sent. ``compare_digest``
    against ``_BRIDGE_TOKEN`` is the final gate either way.
    """

    candidate: str | None = None
    if authorization:
        # Spec: scheme must be Bearer, case-insensitive; whitespace
        # between scheme and token allowed per RFC 7235 §2.1.
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            candidate = parts[1].strip()
    if candidate is None:
        # Treat empty string the same as missing — secrets.compare_digest
        # would happily compare two empty strings as equal if _BRIDGE_TOKEN
        # were ever empty, but we'd rather 403 explicitly.
        candidate = (token or "").strip() or None

    if not candidate or not secrets.compare_digest(candidate, _BRIDGE_TOKEN):
        raise HTTPException(status_code=403, detail="无效的 bridge token")


def _pkce_s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _oauth_default_redirect_uri() -> str:
    return f"http://127.0.0.1:{_main_server_port()}{_OAUTH_REDIRECT_PATH}"


def _oauth_redirect_uri_for_request(request: Request) -> str:
    # The main service signs this public origin; the instance middleware sets
    # the scope only after verifying a loopback method/path/origin proof.
    public_origin = request.scope.get("neko.market_public_origin")
    if public_origin:
        return public_origin + _OAUTH_REDIRECT_PATH
    host = request.url.hostname or "127.0.0.1"
    port = request.url.port
    # OAuth loopback callbacks should stay on loopback even if the Host header
    # was an IPv6 or localhost spelling; this avoids custom protocol handling.
    if host in {"localhost", "::1"}:
        host = "127.0.0.1"
    netloc = host if port is None else f"{host}:{port}"
    return f"{request.url.scheme}://{netloc}{_OAUTH_REDIRECT_PATH}"


def _normalized_base_url(value: str) -> str:
    return (value or "").strip().rstrip("/")


def _safe_url_log_origin(value: str) -> str:
    """Return only scheme and host, excluding credentials, path and query."""
    try:
        parsed = urlparse(value)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return "unavailable"
    if scheme not in {"http", "https"} or not hostname:
        return "unavailable"
    display_host = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if scheme == "https" else 80
    port_suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{scheme}://{display_host}{port_suffix}"


def _market_api_log_origin() -> str:
    """Return only the non-secret Market origin for diagnostics."""

    return _safe_url_log_origin(MARKET_API_URL)


def _safe_market_request_id(value: Any) -> str:
    """Keep a bounded, single-line request id or replace it entirely."""

    if not isinstance(value, str):
        return "unavailable"
    cleaned = value.strip()
    if (
        not cleaned
        or len(cleaned) > 128
        or any(
            not (char.isascii() and (char.isalnum() or char in "._:-"))
            for char in cleaned
        )
    ):
        return "unavailable"
    return cleaned


def _market_auth_http_failure_category(status_code: int) -> str:
    if status_code in {401, 403}:
        return "credential_rejected"
    if status_code == 409:
        return "identity_conflict"
    if status_code == 429:
        return "rate_limited"
    if status_code == 408 or status_code >= 500:
        return "market_unavailable"
    return "unexpected_status"


def _market_auth_network_failure_category(exc: httpx.HTTPError) -> str:
    httpx = load_httpx()
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connection_error"
    if isinstance(exc, httpx.TransportError):
        return "transport_error"
    return "request_error"


def _auth_oauth_http_failure_category(status_code: int) -> str:
    if status_code in {400, 401, 403}:
        return "credential_rejected"
    if status_code == 429:
        return "rate_limited"
    if status_code >= 500:
        return "auth_unavailable"
    return "unexpected_status"


def _log_auth_oauth_failure(
    operation: str,
    *,
    category: str,
    status: int | str,
    request_id: Any,
    started_at: float,
    debug: bool = False,
) -> None:
    log = logger.debug if debug else logger.warning
    log(
        "[market-auth] Auth OAuth request failed "
        "operation={} category={} status={} request_id={} elapsed_ms={} origin={}",
        operation,
        category,
        status,
        _safe_market_request_id(request_id),
        max(0, round((time.monotonic() - started_at) * 1000)),
        _safe_url_log_origin(NEKO_AUTH_URL),
    )


def _market_download_http_failure_category(status_code: int) -> str:
    if status_code in {401, 403}:
        return "download_rejected"
    if status_code == 404:
        return "package_not_found"
    if status_code == 429:
        return "rate_limited"
    if status_code >= 500:
        return "upstream_unavailable"
    return "unexpected_status"


def _auth_issuer() -> str:
    base = _normalized_base_url(NEKO_AUTH_URL)
    return f"{base}/" if base else ""


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    if isinstance(payload.get("user"), dict):
        payload = {**payload, "user": scrub_non_finite_numbers(payload["user"])}
    atomic_write_json(path, payload, ensure_ascii=False, indent=2)
    try:
        path.chmod(0o600)
    except OSError as exc:
        logger.warning("Failed to tighten {} permissions: {}", path, exc)


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read JSON file {}: {}", path, exc)
        return None
    return data if isinstance(data, dict) else None


def _oauth_token_snapshot_matches(snapshot: dict[str, Any]) -> bool:
    """CAS guard for async OAuth work that may finish after logout/re-login."""

    with _OAUTH_STATE_FILE_LOCK:
        current = _read_json_file(_OAUTH_TOKEN_FILE)
        if not current:
            return False
        expected_token = snapshot.get("access_token")
        current_token = current.get("access_token")
        if not (
            isinstance(expected_token, str)
            and isinstance(current_token, str)
            and secrets.compare_digest(expected_token, current_token)
        ):
            return False
        expected_session = snapshot.get("session_id")
        if isinstance(expected_session, str) and expected_session:
            current_session = current.get("session_id")
            if not (
                isinstance(current_session, str)
                and secrets.compare_digest(expected_session, current_session)
            ):
                return False
        expected_revision = _oauth_state_revision(snapshot)
        current_revision = _oauth_state_revision(current)
        return (
            current.get("refresh_generation") == snapshot.get("refresh_generation")
            and expected_revision is not None
            and current_revision == expected_revision
        )


def _current_oauth_token_for_same_session_snapshot(
    snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    """Return the current token when only same-session state won the CAS race.

    This deliberately ignores ``state_revision`` because a newer revision is
    the expected cause of this recovery path. It only proves that the session
    identity has not been replaced.
    """

    with _OAUTH_STATE_FILE_LOCK:
        current = _read_json_file(_OAUTH_TOKEN_FILE)
        if (
            not current
            or not _oauth_token_provenance_matches(current)
            or current.get("access_token") != snapshot.get("access_token")
            or current.get("session_id") != snapshot.get("session_id")
            or current.get("refresh_generation") != snapshot.get("refresh_generation")
        ):
            return None
        return current


def _current_oauth_token_for_invalidated_snapshot(
    snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    """Return a same-session CAS winner only after subject verification."""

    current = _current_oauth_token_for_same_session_snapshot(snapshot)
    if current is None or not _oauth_subject_is_verified(current):
        return None
    return current


def _oauth_status_after_cas_conflict(
    snapshot: dict[str, Any],
) -> MarketOAuthStatusResponse:
    current = _current_oauth_token_for_same_session_snapshot(snapshot)
    if current is None:
        return MarketOAuthStatusResponse(
            authenticated=False,
            market_web_url=MARKET_WEB_URL,
        )
    if not _oauth_subject_is_verified(current):
        if current.get("subject_pending") is True:
            return MarketOAuthStatusResponse(
                authenticated=False,
                auth_state="pending",
                retryable=True,
                expires_at=current.get("expires_at"),
                market_web_url=MARKET_WEB_URL,
            )
        return MarketOAuthStatusResponse(
            authenticated=False,
            market_web_url=MARKET_WEB_URL,
        )

    current_state = current.get("market_state")
    if current_state not in get_args(MarketOAuthState):
        current_state = "unavailable"
    current_user = current.get("user")
    return MarketOAuthStatusResponse(
        authenticated=True,
        auth_state="ready",
        market_state=current_state,
        retryable=current_state == "unavailable",
        user=current_user if isinstance(current_user, dict) else None,
        expires_at=current.get("expires_at"),
        market_web_url=MARKET_WEB_URL,
    )


def _write_oauth_token_if_matches(
    snapshot: dict[str, Any],
    payload: dict[str, Any],
) -> bool:
    with _OAUTH_STATE_FILE_LOCK:
        if not _oauth_token_snapshot_matches(snapshot):
            return False
        revision = _oauth_state_revision(snapshot)
        if revision is None:
            return False
        payload["state_revision"] = revision + 1
        _write_private_json(_OAUTH_TOKEN_FILE, payload)
        return True


def _commit_refreshed_oauth_token_sync(
    current: dict[str, Any],
    refreshed: dict[str, Any],
) -> dict[str, Any] | None:
    """Commit refreshed credentials atomically under ``_OAUTH_STATE_FILE_LOCK``."""

    with _OAUTH_STATE_FILE_LOCK:
        if _write_oauth_token_if_matches(current, refreshed):
            return refreshed
        latest = _current_oauth_token_for_same_session_snapshot(current)
        if latest is None:
            return None
        merged = dict(latest)
        for key in (
            "access_token",
            "refresh_token",
            "token_type",
            "scope",
            "expires_at",
            "auth_url",
            "issuer",
            "client_id",
            "refresh_generation",
            "updated_at",
            "refreshed_at",
        ):
            if key in refreshed:
                merged[key] = refreshed[key]
        merged.pop("market_user_verified_at", None)
        if _write_oauth_token_if_matches(latest, merged):
            return merged
        return None


def _unlink_oauth_token_if_matches(snapshot: dict[str, Any]) -> bool:
    with _OAUTH_STATE_FILE_LOCK:
        if not _oauth_token_snapshot_matches(snapshot):
            return False
        _unlink_if_exists(_OAUTH_TOKEN_FILE)
        return True


def _unlink_oauth_token_if_unchanged(expected_token: dict[str, Any]) -> bool:
    with _OAUTH_STATE_FILE_LOCK:
        current = _read_json_file(_OAUTH_TOKEN_FILE)
        if current != expected_token:
            return False
        _unlink_if_exists(_OAUTH_TOKEN_FILE)
        return True


def _start_oauth_session_sync(pending_payload: dict[str, Any]) -> None:
    with _OAUTH_STATE_FILE_LOCK:
        _unlink_if_exists(_OAUTH_CALLBACK_FILE)
        _write_private_json(_OAUTH_PENDING_FILE, pending_payload)


def _commit_oauth_callback_sync(code: str, state: str) -> str:
    with _OAUTH_STATE_FILE_LOCK:
        pending = _read_json_file(_OAUTH_PENDING_FILE)
        if not pending:
            return "not_started"
        if time.time() > float(pending.get("expires_at") or 0):
            _unlink_if_exists(_OAUTH_PENDING_FILE)
            return "expired"
        expected_state = str(pending.get("state") or "")
        if not expected_state or not secrets.compare_digest(state, expected_state):
            return "state_mismatch"
        _write_private_json(
            _OAUTH_CALLBACK_FILE,
            {"code": code, "state": state, "timestamp": time.time()},
        )
        return "ok"


def _read_oauth_complete_inputs_sync() -> (
    tuple[str, dict[str, Any] | None, dict[str, Any] | None]
):
    with _OAUTH_STATE_FILE_LOCK:
        pending = _read_json_file(_OAUTH_PENDING_FILE)
        if not pending:
            return "not_started", None, None
        if time.time() > float(pending.get("expires_at") or 0):
            _clear_oauth_session()
            return "expired", None, None
        callback = _read_json_file(_OAUTH_CALLBACK_FILE)
        if not callback:
            return "waiting", pending, None
        state = str(callback.get("state") or "")
        if not state or not secrets.compare_digest(state, str(pending.get("state") or "")):
            _unlink_if_exists(_OAUTH_CALLBACK_FILE)
            return "state_mismatch", pending, callback
        return "ok", pending, callback


def _is_active_oauth_session_unlocked(expected_state: str) -> bool:
    current = _read_json_file(_OAUTH_PENDING_FILE)
    current_state = str(current.get("state") or "") if current else ""
    return (
        bool(current_state)
        and secrets.compare_digest(current_state, expected_state)
        and time.time() <= float(current.get("expires_at") or 0)
    )


def _reject_active_oauth_session_sync(expected_state: str) -> bool:
    with _OAUTH_STATE_FILE_LOCK:
        if not _is_active_oauth_session_unlocked(expected_state):
            return False
        _clear_oauth_session()
        return True


def _commit_completed_oauth_session_sync(
    expected_state: str,
    stored: dict[str, Any],
) -> bool:
    with _OAUTH_STATE_FILE_LOCK:
        if not _is_active_oauth_session_unlocked(expected_state):
            return False
        _write_private_json(_OAUTH_TOKEN_FILE, stored)
        _clear_account_summary_cache()
        _clear_oauth_session()
        return True


def _logout_oauth_sync() -> dict[str, Any] | None:
    with _OAUTH_STATE_FILE_LOCK:
        token_data = _read_json_file(_OAUTH_TOKEN_FILE)
        _clear_account_summary_cache()
        _unlink_if_exists(_OAUTH_TOKEN_FILE)
        _unlink_if_exists(_OAUTH_PENDING_FILE)
        _unlink_if_exists(_OAUTH_CALLBACK_FILE)
        return token_data


def _market_token_expires_soon(token_data: dict[str, Any]) -> bool:
    expires_at = token_data.get("expires_at")
    if expires_at is None:
        return False
    try:
        return float(expires_at) <= time.time() + _OAUTH_EXPIRE_SKEW_SECONDS
    except (TypeError, ValueError):
        return True


def _market_token_is_expired(token_data: dict[str, Any]) -> bool:
    expires_at = token_data.get("expires_at")
    if expires_at is None:
        return False
    try:
        return float(expires_at) <= time.time()
    except (TypeError, ValueError):
        return True


def _oauth_state_revision(token_data: dict[str, Any]) -> int | None:
    value = token_data.get("state_revision", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _oauth_subject_is_verified(token_data: dict[str, Any]) -> bool:
    subject = token_data.get("subject")
    return (
        token_data.get("subject_pending") is False
        and isinstance(subject, str)
        and bool(subject.strip())
    )


def _oauth_token_provenance_matches(token_data: dict[str, Any]) -> bool:
    if token_data.get("auth_url") != _normalized_base_url(NEKO_AUTH_URL):
        return False
    if token_data.get("issuer") != _auth_issuer():
        return False
    if token_data.get("client_id") != _OAUTH_CLIENT_ID:
        return False
    subject = token_data.get("subject")
    if (
        not (isinstance(subject, str) and subject.strip())
        and token_data.get("subject_pending") is not True
    ):
        return False
    try:
        int(token_data.get("refresh_generation"))
    except (TypeError, ValueError):
        return False
    if _oauth_state_revision(token_data) is None:
        return False

    granted = _normalize_oauth_scopes(str(token_data.get("scope") or "").split())
    required = _normalize_oauth_scopes(_OAUTH_SCOPE.split())
    return required.issubset(granted)


def _normalize_oauth_scopes(scopes: Iterable[str]) -> set[str]:
    return {
        _OAUTH_SCOPE_ALIASES.get(scope.strip(), scope.strip())
        for scope in scopes
        if scope.strip()
    }


def _fresh_cached_market_user(token_data: dict[str, Any]) -> dict[str, Any] | None:
    user = token_data.get("user")
    if not isinstance(user, dict):
        return None
    if token_data.get("market_api_url_last_verified") != _normalized_base_url(MARKET_API_URL):
        return None
    try:
        verified_at = float(token_data.get("market_user_verified_at"))
    except (TypeError, ValueError):
        return None
    if verified_at <= time.time() - _MARKET_USER_STATUS_TTL_SECONDS:
        return None
    return user


def _extract_subject(user: dict[str, Any] | None) -> str | None:
    if not isinstance(user, dict):
        return None
    for key in ("auth_user_id", "ory_subject", "sub", "id"):
        value = user.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, int):
            return str(value)
    return None


def _extract_auth_subject(user: dict[str, Any] | None) -> str | None:
    """Extract the OIDC subject; ordinary profile IDs are not authentication."""

    if not isinstance(user, dict):
        return None
    subject = user.get("sub")
    if isinstance(subject, str) and subject.strip():
        return subject.strip()
    return None


async def _ensure_valid_oauth_token(
    *,
    force_refresh: bool = False,
    rejected_access_token: str | None = None,
) -> dict[str, Any] | None:
    token_data = _read_json_file(_OAUTH_TOKEN_FILE)
    if not token_data or not token_data.get("access_token"):
        return None
    if not _oauth_token_provenance_matches(token_data):
        logger.info("Skip saved Auth token: auth_url/client_id provenance mismatch")
        await asyncio.to_thread(_unlink_oauth_token_if_unchanged, token_data)
        return None
    if (
        rejected_access_token is not None
        and token_data.get("access_token") != rejected_access_token
    ):
        return token_data
    if not force_refresh and not _market_token_expires_soon(token_data):
        return token_data
    if not token_data.get("refresh_token"):
        logger.info("Saved Auth token is expired and has no refresh token")
        await asyncio.to_thread(_unlink_oauth_token_if_matches, token_data)
        return None

    async with _OAUTH_REFRESH_LOCK:
        current = _read_json_file(_OAUTH_TOKEN_FILE)
        if not current or not current.get("access_token"):
            return None
        if not _oauth_token_provenance_matches(current):
            return None
        if (
            rejected_access_token is not None
            and current.get("access_token") != rejected_access_token
        ):
            return current
        if not force_refresh and not _market_token_expires_soon(current):
            return current
        if not current.get("refresh_token"):
            await asyncio.to_thread(_unlink_oauth_token_if_matches, current)
            return None

        try:
            refreshed = await _refresh_oauth_token(current)
        except HTTPException as exc:
            logger.info("Auth token refresh failed: {}", exc.detail)
            if exc.status_code == 401:
                await asyncio.to_thread(_unlink_oauth_token_if_matches, current)
                return None
            if force_refresh:
                raise
            if not _market_token_is_expired(current):
                return current
            return None

        commit_task = asyncio.create_task(
            asyncio.to_thread(_commit_refreshed_oauth_token_sync, current, refreshed)
        )
        cancelled = False
        while True:
            try:
                committed = await asyncio.shield(commit_task)
                break
            except asyncio.CancelledError:
                cancelled = True
                if commit_task.cancelled():
                    raise
        if committed is None:
            revoke_task = asyncio.create_task(_revoke_oauth_token_best_effort(refreshed))
            while True:
                try:
                    await asyncio.shield(revoke_task)
                    break
                except asyncio.CancelledError:
                    cancelled = True
                    if revoke_task.cancelled():
                        raise
            if cancelled:
                raise asyncio.CancelledError
            return None
        if cancelled:
            raise asyncio.CancelledError
        return committed


def _unlink_if_exists(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Failed to remove {}: {}", path, exc)


def _clear_oauth_session() -> None:
    with _OAUTH_STATE_FILE_LOCK:
        _unlink_if_exists(_OAUTH_PENDING_FILE)
        _unlink_if_exists(_OAUTH_CALLBACK_FILE)


async def _require_active_oauth_session(
    expected_state: str,
    token_payload: dict[str, Any],
) -> None:
    """Reject a completion whose browser session was logged out or replaced."""

    def _is_active_sync() -> bool:
        with _OAUTH_STATE_FILE_LOCK:
            return _is_active_oauth_session_unlocked(expected_state)

    if await asyncio.to_thread(_is_active_sync):
        return
    await _revoke_oauth_token_best_effort(token_payload)
    raise HTTPException(status_code=409, detail="oauth_session_cancelled")


async def _exchange_oauth_code(
    code: str,
    code_verifier: str,
    redirect_uri: str,
) -> dict[str, Any]:
    httpx = await ensure_httpx()
    started_at = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            res = await client.post(
                f"{NEKO_AUTH_URL.rstrip('/')}/oauth2/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": _OAUTH_CLIENT_ID,
                    "code": code,
                    "code_verifier": code_verifier,
                    "redirect_uri": redirect_uri,
                },
                headers={
                    "accept": "application/json",
                    "content-type": "application/x-www-form-urlencoded",
                },
            )
            res.raise_for_status()
            data = res.json()
    except httpx.HTTPStatusError as exc:
        _log_auth_oauth_failure(
            "exchange",
            category=_auth_oauth_http_failure_category(exc.response.status_code),
            status=exc.response.status_code,
            request_id=exc.response.headers.get("x-request-id"),
            started_at=started_at,
        )
        raise HTTPException(status_code=400, detail="Auth OAuth token 交换失败") from exc
    except httpx.HTTPError as exc:
        _log_auth_oauth_failure(
            "exchange",
            category=_market_auth_network_failure_category(exc),
            status="unavailable",
            request_id=None,
            started_at=started_at,
        )
        raise HTTPException(status_code=502, detail="无法连接 Auth OAuth 服务") from exc

    if not isinstance(data, dict) or not data.get("access_token"):
        raise HTTPException(status_code=502, detail="Auth OAuth token 响应无效")
    return data


async def _refresh_oauth_token(token_data: dict[str, Any]) -> dict[str, Any]:
    refresh_token = token_data.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise HTTPException(status_code=401, detail="缺少 refresh token")

    httpx = await ensure_httpx()
    started_at = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            res = await client.post(
                f"{NEKO_AUTH_URL.rstrip('/')}/oauth2/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": _OAUTH_CLIENT_ID,
                },
                headers={
                    "accept": "application/json",
                    "content-type": "application/x-www-form-urlencoded",
                },
            )
            res.raise_for_status()
            try:
                payload = res.json()
            except (TypeError, ValueError) as exc:
                # A 2xx HTML/empty gateway reply is an invalid Auth response,
                # never a raw JSON exception or a diagnostic containing its body.
                _log_auth_oauth_failure(
                    "refresh", category="invalid_response", status=res.status_code,
                    request_id=res.headers.get("x-request-id"), started_at=started_at,
                )
                raise HTTPException(status_code=502, detail="Auth refresh token 响应无效") from exc
    except httpx.HTTPStatusError as exc:
        _log_auth_oauth_failure(
            "refresh",
            category=_auth_oauth_http_failure_category(exc.response.status_code),
            status=exc.response.status_code,
            request_id=exc.response.headers.get("x-request-id"),
            started_at=started_at,
        )
        if exc.response.status_code in {400, 401, 403}:
            raise HTTPException(status_code=401, detail="Auth refresh token 已失效") from exc
        raise HTTPException(status_code=502, detail="无法连接 Auth OAuth 服务") from exc
    except httpx.HTTPError as exc:
        _log_auth_oauth_failure(
            "refresh",
            category=_market_auth_network_failure_category(exc),
            status="unavailable",
            request_id=None,
            started_at=started_at,
        )
        raise HTTPException(status_code=502, detail="无法连接 Auth OAuth 服务") from exc

    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise HTTPException(status_code=502, detail="Auth refresh token 响应无效")

    now = time.time()
    expires_in = int(payload.get("expires_in") or 3600)
    refreshed = dict(token_data)
    refreshed.update(
        {
            "access_token": payload.get("access_token"),
            "refresh_token": payload.get("refresh_token") or refresh_token,
            "token_type": payload.get("token_type", token_data.get("token_type", "bearer")),
            "scope": payload.get("scope", token_data.get("scope", _OAUTH_SCOPE)),
            "expires_at": now + expires_in,
            "auth_url": _normalized_base_url(NEKO_AUTH_URL),
            "issuer": _auth_issuer(),
            "client_id": _OAUTH_CLIENT_ID,
            "refresh_generation": int(token_data.get("refresh_generation") or 0) + 1,
            "updated_at": now,
            "refreshed_at": now,
        }
    )
    refreshed.pop("market_user_verified_at", None)
    return refreshed


async def _revoke_oauth_token_best_effort(token_data: dict[str, Any]) -> None:
    httpx = await ensure_httpx()
    tokens = [
        ("refresh_token", token_data.get("refresh_token")),
        ("access_token", token_data.get("access_token")),
    ]
    async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
        for token_type_hint, token_value in tokens:
            if not isinstance(token_value, str) or not token_value:
                continue
            started_at = time.monotonic()
            try:
                response = await client.post(
                    f"{NEKO_AUTH_URL.rstrip('/')}/oauth2/revoke",
                    data={
                        "token": token_value,
                        "token_type_hint": token_type_hint,
                        "client_id": _OAUTH_CLIENT_ID,
                    },
                    headers={
                        "accept": "application/json",
                        "content-type": "application/x-www-form-urlencoded",
                    },
                )
                if response.status_code >= 400:
                    _log_auth_oauth_failure(
                        "revoke",
                        category=_auth_oauth_http_failure_category(
                            response.status_code
                        ),
                        status=response.status_code,
                        request_id=response.headers.get("x-request-id"),
                        started_at=started_at,
                        debug=True,
                    )
            except httpx.HTTPError as exc:
                _log_auth_oauth_failure(
                    "revoke",
                    category=_market_auth_network_failure_category(exc),
                    status="unavailable",
                    request_id=None,
                    started_at=started_at,
                    debug=True,
                )


def _unauthenticated_account_summary() -> MarketOAuthAccountSummaryResponse:
    return MarketOAuthAccountSummaryResponse(
        authenticated=False,
        sources={
            "auth": MarketOAuthAccountSource(status="unavailable"),
            "market": MarketOAuthAccountSource(status="unavailable"),
            # Community profile lookup requires a server-only Market token.
            "community": MarketOAuthAccountSource(status="unavailable"),
        },
    )


def _account_summary_for_invalidated_snapshot(
    snapshot: dict[str, Any],
) -> MarketOAuthAccountSummaryResponse:
    current = _current_oauth_token_for_invalidated_snapshot(snapshot)
    if current is None:
        return _unauthenticated_account_summary()
    return MarketOAuthAccountSummaryResponse(
        authenticated=True,
        sources={
            "auth": MarketOAuthAccountSource(status="unavailable"),
            "market": MarketOAuthAccountSource(status="unavailable"),
            "community": MarketOAuthAccountSource(status="unavailable"),
        },
        expires_at=current.get("expires_at"),
    )


def _account_summary_cache_key(token_data: dict[str, Any]) -> tuple[str, str, int]:
    return (
        str(token_data.get("subject") or ""),
        str(token_data.get("session_id") or ""),
        int(token_data.get("refresh_generation") or 0),
    )


def _fresh_account_summary(cache_key: tuple[str, str, int]) -> dict[str, Any] | None:
    cached = _ACCOUNT_SUMMARY_CACHE
    if not cached or cached.get("key") != cache_key:
        return None
    if float(cached.get("expires_at") or 0) <= time.time():
        return None
    payload = cached.get("payload")
    return payload if isinstance(payload, dict) else None


def _store_account_summary(
    cache_key: tuple[str, str, int],
    summary: MarketOAuthAccountSummaryResponse,
) -> None:
    global _ACCOUNT_SUMMARY_CACHE
    _ACCOUNT_SUMMARY_CACHE = {
        "key": cache_key,
        "expires_at": time.time() + _ACCOUNT_SUMMARY_TTL_SECONDS,
        "payload": summary.model_dump(mode="json"),
    }


def _store_account_summary_if_snapshot_matches_sync(
    snapshot: dict[str, Any],
    cache_key: tuple[str, str, int],
    summary: MarketOAuthAccountSummaryResponse,
) -> bool:
    """Persist account summary cache only while ``snapshot`` is still current."""

    with _OAUTH_STATE_FILE_LOCK:
        if not _oauth_token_snapshot_matches(snapshot):
            return False
        _store_account_summary(cache_key, summary)
        return True


def _clear_account_summary_cache() -> None:
    global _ACCOUNT_SUMMARY_CACHE
    _ACCOUNT_SUMMARY_CACHE = None


class _OAuthAccessTokenRejected(Exception):
    """Auth userinfo rejected a token that may need an early refresh."""


@dataclasses.dataclass(frozen=True)
class _MarketUserProbe:
    state: MarketOAuthState
    user: dict[str, Any] | None = None
    retryable: bool = False
    status_code: int | None = None


def _market_oauth_state_message(state: MarketOAuthState) -> str:
    return f"auth_login_complete:{state}"


async def _fetch_auth_userinfo(access_token: Any) -> dict[str, Any] | None:
    if not isinstance(access_token, str) or not access_token:
        return None
    httpx = await ensure_httpx()
    started_at = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            res = await client.get(
                f"{NEKO_AUTH_URL.rstrip('/')}/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if res.status_code != 200:
                headers = getattr(res, "headers", {})
                _log_auth_oauth_failure(
                    "userinfo",
                    category=_auth_oauth_http_failure_category(res.status_code),
                    status=res.status_code,
                    request_id=(
                        headers.get("x-request-id")
                        if hasattr(headers, "get")
                        else None
                    ),
                    started_at=started_at,
                )
            if res.status_code in {401, 403}:
                raise _OAuthAccessTokenRejected
            if res.status_code != 200:
                return None
            try:
                data = res.json()
            except (TypeError, ValueError):
                _log_auth_oauth_failure(
                    "userinfo",
                    category="invalid_response",
                    status=res.status_code,
                    request_id=(
                        res.headers.get("x-request-id")
                        if hasattr(res.headers, "get")
                        else None
                    ),
                    started_at=started_at,
                )
                return None
    except httpx.HTTPError as exc:
        _log_auth_oauth_failure(
            "userinfo",
            category=_market_auth_network_failure_category(exc),
            status="unavailable",
            request_id=None,
            started_at=started_at,
        )
        return None
    return data if isinstance(data, dict) else None


async def _fetch_current_market_user(token_data: dict[str, Any]) -> dict[str, Any] | None:
    cached = _fresh_cached_market_user(token_data)
    if cached is not None:
        return cached
    return await _fetch_market_user(token_data.get("access_token"))


def _optional_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _optional_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _build_account_summary(
    token_data: dict[str, Any],
    auth_user: dict[str, Any] | None,
    market_user: dict[str, Any] | None,
) -> MarketOAuthAccountSummaryResponse:
    auth_user = auth_user or {}
    market_user = market_user or {}
    account_summary = market_user.get("account_summary")
    if not isinstance(account_summary, dict):
        account_summary = {}

    # Market may later project a Community profile server-to-server.  The
    # desktop only reads that already-sanitized projection and never calls
    # Community or receives its privileged service credential.
    profile = MarketOAuthAccountProfile(
        display_name=(
            _optional_text(market_user.get("display_name"))
            or _optional_text(auth_user.get("name"))
        ),
        username=(
            _optional_text(auth_user.get("preferred_username"))
            or _optional_text(market_user.get("username"))
        ),
        avatar_url=(
            _optional_text(market_user.get("avatar_url"))
            or _optional_text(auth_user.get("picture"))
        ),
        login_method=_optional_text(auth_user.get("login_method_kind")),
    )
    market = MarketOAuthAccountMarket(
        member_days=_optional_nonnegative_int(account_summary.get("member_days")),
        published_plugins=_optional_nonnegative_int(account_summary.get("published_plugins")),
        installed_plugins=_optional_nonnegative_int(account_summary.get("installed_plugins")),
        total_downloads=_optional_nonnegative_int(account_summary.get("total_downloads")),
    )
    return MarketOAuthAccountSummaryResponse(
        authenticated=True,
        profile=profile,
        market=market,
        sources={
            "auth": MarketOAuthAccountSource(
                status="ready" if auth_user else "unavailable"
            ),
            "market": MarketOAuthAccountSource(
                status="ready" if market_user else "unavailable"
            ),
            "community": MarketOAuthAccountSource(status="unavailable"),
        },
        expires_at=token_data.get("expires_at"),
    )


async def _fetch_market_user(
    access_token: Any,
) -> dict[str, Any] | None:
    probe = await _probe_market_user(access_token)
    return probe.user


def _log_invalid_market_user_response(response: Any, started_at: float) -> None:
    headers = getattr(response, "headers", {})
    request_id = _safe_market_request_id(
        headers.get("x-request-id") if hasattr(headers, "get") else None
    )
    logger.warning(
        "[market-auth] Market user verification failed "
        "category=invalid_response status={} request_id={} elapsed_ms={} origin={}",
        getattr(response, "status_code", "unavailable"),
        request_id,
        max(0, round((time.monotonic() - started_at) * 1000)),
        _market_api_log_origin(),
    )


async def _probe_market_user(access_token: Any) -> _MarketUserProbe:
    if not isinstance(access_token, str) or not access_token:
        return _MarketUserProbe(state="invalid_response")
    httpx = await ensure_httpx()
    started_at = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            res = await client.get(
                f"{MARKET_API_URL.rstrip('/')}/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if res.status_code != 200:
                headers = getattr(res, "headers", {})
                request_id = _safe_market_request_id(
                    headers.get("x-request-id") if hasattr(headers, "get") else None
                )
                elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
                logger.warning(
                    "[market-auth] Market user verification failed "
                    "category={} status={} request_id={} elapsed_ms={} origin={}",
                    _market_auth_http_failure_category(res.status_code),
                    res.status_code,
                    request_id,
                    elapsed_ms,
                    _market_api_log_origin(),
                )
                if res.status_code == 401:
                    return _MarketUserProbe(
                        state="token_rejected",
                        status_code=res.status_code,
                    )
                if res.status_code == 403:
                    return _MarketUserProbe(
                        state="forbidden",
                        status_code=res.status_code,
                    )
                if res.status_code == 409:
                    return _MarketUserProbe(
                        state="identity_conflict",
                        status_code=res.status_code,
                    )
                if res.status_code not in {408, 429} and res.status_code < 500:
                    return _MarketUserProbe(
                        state="invalid_response",
                        status_code=res.status_code,
                    )
                return _MarketUserProbe(
                    state="unavailable",
                    retryable=True,
                    status_code=res.status_code,
                )
            try:
                data = res.json()
            except (TypeError, ValueError):
                _log_invalid_market_user_response(res, started_at)
                return _MarketUserProbe(
                    state="invalid_response",
                    status_code=res.status_code,
                )
    except httpx.HTTPError as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-auth] Market user verification failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _market_auth_network_failure_category(exc),
            elapsed_ms,
            _market_api_log_origin(),
        )
        return _MarketUserProbe(state="unavailable", retryable=True)
    if not isinstance(data, dict) or not _extract_subject(data):
        _log_invalid_market_user_response(res, started_at)
        return _MarketUserProbe(
            state="invalid_response",
            status_code=res.status_code,
        )
    return _MarketUserProbe(
        state="ready",
        user=data,
        status_code=res.status_code,
    )


_download_count_tasks: set[asyncio.Task[None]] = set()


def _market_numeric_plugin_id(plugin_id: str | None) -> str | None:
    text = str(plugin_id or "").strip()
    # str.isdigit() accepts superscripts and other non-ASCII digits.
    if not text.isascii() or not text.isdigit():
        return None
    return text


def _client_download_params(
    *,
    operation: str,
    event_id: str,
    version: str | None,
    channel: str | None,
    package_sha256: str | None,
) -> dict[str, str]:
    params = {"source": "client", "operation": operation, "event_id": event_id}
    if version and version.strip():
        params["version"] = version.strip()[:50]
    if channel and channel.strip():
        params["channel"] = channel.strip()[:16]
    digest = str(package_sha256 or "").strip().lower()
    if len(digest) == 64 and all(character in "0123456789abcdef" for character in digest):
        params["package_sha256"] = digest
    return params


async def _post_market_download_count(
    market_id: str,
    *,
    operation: str,
    event_id: str,
    version: str | None,
    channel: str | None,
    package_sha256: str | None,
) -> None:
    started_at = time.monotonic()
    try:
        base_url = _normalized_base_url(MARKET_API_URL)
        if not base_url:
            return
        url = f"{base_url}/api/v1/plugins/{quote(market_id, safe='')}/download"
        # Phase timeouts do not bound a response that keeps trickling in.
        async with asyncio.timeout(_MARKET_RELEASE_CHECK_TIMEOUT):
            async with _market_catalog_client() as client:
                response = await client.post(
                    url,
                    params=_client_download_params(
                        operation=operation,
                        event_id=event_id,
                        version=version,
                        channel=channel,
                        package_sha256=package_sha256,
                    ),
                )
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        if response.status_code >= 400:
            logger.info(
                "[market-download-count] rejected status={} plugin_id={} elapsed_ms={}",
                response.status_code,
                market_id,
                elapsed_ms,
            )
    except Exception as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.info(
            "[market-download-count] request failed plugin_id={} error={} elapsed_ms={}",
            market_id,
            type(exc).__name__,
            elapsed_ms,
        )


def _record_market_download_best_effort(
    payload: MarketInstallRequest,
    task_id: str,
) -> None:
    """Report a successful plugin-center download without a Market login.

    An override installs the Market package over a bundled copy and counts
    as an install.

    Send the HTTP request in the background so the local operation completes
    independently of Market's response.
    """

    market_id = _market_numeric_plugin_id(payload.plugin_id)
    if market_id is None:
        return
    operation = "install" if payload.mode == "override_builtin" else payload.mode
    # Repeated reports for the same task must reuse the same event ID.
    event_id = str(uuid5(NAMESPACE_URL, f"market-download:{task_id}"))
    request = _post_market_download_count(
        market_id,
        operation=operation,
        event_id=event_id,
        version=payload.version,
        channel=payload.channel,
        package_sha256=payload.package_sha256,
    )
    try:
        task = asyncio.create_task(request, name="market-download-count")
    except Exception as exc:
        request.close()
        logger.warning(
            "[market-download-count] scheduling failed plugin_id={} error={} errno={}",
            market_id,
            type(exc).__name__,
            exc.errno if isinstance(exc, OSError) else None,
        )
        return
    _download_count_tasks.add(task)
    task.add_done_callback(_download_count_tasks.discard)


async def _report_market_install_best_effort(
    payload: MarketInstallRequest,
    task: dict[str, Any],
) -> None:
    try:
        await _report_market_install(payload, task)
    except Exception as exc:
        logger.warning(
            "[market-install-report] unexpected failure error={} errno={}",
            type(exc).__name__,
            exc.errno if isinstance(exc, OSError) else None,
        )


async def _report_market_install(
    payload: MarketInstallRequest,
    task: dict[str, Any],
) -> None:
    token_data = await _ensure_valid_oauth_token()
    if not token_data or not token_data.get("access_token"):
        return

    market_plugin_id_text = _market_numeric_plugin_id(payload.plugin_id)
    if market_plugin_id_text is None:
        logger.debug(
            "Skip Market install report: plugin_id is not a Market numeric id: {}",
            payload.plugin_id,
        )
        return
    market_plugin_id = int(market_plugin_id_text)

    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    install = result.get("install") if isinstance(result, dict) else {}
    if not isinstance(install, dict):
        install = {}

    httpx = await ensure_httpx()
    report_payload = {
        "plugin_id": market_plugin_id,
        "version": payload.version,
        "channel": payload.channel or install.get("channel"),
        "package_sha256": payload.package_sha256 or install.get("package_sha256"),
        "payload_hash": payload.payload_hash or install.get("payload_hash"),
        "installed_plugin_id": install.get("plugin_id") or payload.expected_plugin_toml_id,
        "client_id": _OAUTH_CLIENT_ID,
    }
    started_at = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            res = await client.post(
                f"{MARKET_API_URL.rstrip('/')}/api/v1/me/installs",
                headers={
                    "Authorization": f"Bearer {token_data['access_token']}",
                    "Content-Type": "application/json",
                },
                json=report_payload,
            )
            if res.status_code == 401:
                logger.info(
                    "[market-install-report] request rejected "
                    "category=credential_rejected status=401 request_id={} "
                    "elapsed_ms={} origin={}",
                    _safe_market_request_id(res.headers.get("x-request-id")),
                    max(0, round((time.monotonic() - started_at) * 1000)),
                    _market_api_log_origin(),
                )
                return
            res.raise_for_status()
            logger.info(
                "Market install reported plugin_id={} version={} status={}",
                market_plugin_id,
                payload.version or "",
                res.status_code,
            )
    except httpx.HTTPStatusError as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-install-report] request failed "
            "category={} status={} request_id={} elapsed_ms={} origin={}",
            _market_auth_http_failure_category(exc.response.status_code),
            exc.response.status_code,
            _safe_market_request_id(exc.response.headers.get("x-request-id")),
            elapsed_ms,
            _market_api_log_origin(),
        )
    except httpx.HTTPError as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-install-report] request failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _market_auth_network_failure_category(exc),
            elapsed_ms,
            _market_api_log_origin(),
        )


async def _bind_market_package_hash(
    payload: MarketInstallRequest,
) -> tuple[MarketInstallRequest, dict[str, Any]]:
    """Bind install bytes to a public, non-yanked Market release.

    Download URLs (including user-selected proxies) remain unchanged. The
    catalogue supplies the hash used to authorize the installed bytes and
    the release metadata recorded for them. This runs before download and
    before taking any plugin operation lock. Returns the bound payload and
    the catalogue row, which later task steps reuse instead of refetching.
    """
    try:
        release = await _fetch_market_release(payload)
    except _MarketCatalogError as exc:
        raise _TaskError(code=exc.code, message=exc.message) from exc
    try:
        raw_hash = release.get("package_sha256")
        authoritative_hash = _normalize_required_sha256(raw_hash if isinstance(raw_hash, str) else None)
    except ValueError as exc:
        raise _TaskError(code="market_release_mismatch", message="市场中没有有效的对应发布版本") from exc
    if authoritative_hash != payload.package_sha256:
        raise _TaskError(code="market_release_mismatch", message="插件包 SHA256 与市场发布记录不一致")

    # Provenance written to the lock and reported to /me/installs comes from
    # the catalogue row, never from the caller. A caller payload_hash is
    # bound to the package bytes, so disagreement is rejected. The caller's
    # canonical URL and published_at are only replaced: the catalogue may
    # move a release to a new URL, and some callers pair published_at with
    # a different release row of the same plugin.
    catalog_payload_hash = str(release.get("payload_hash") or "").strip() or None
    requested_payload_hash = str(payload.payload_hash or "").strip()
    if requested_payload_hash and requested_payload_hash.lower() != (catalog_payload_hash or "").lower():
        raise _TaskError(code="market_release_mismatch", message="插件 payload hash 与市场发布记录不一致")
    catalog_package_url = str(release.get("package_url") or "").strip() or None
    if catalog_package_url is None:
        raise _TaskError(code="market_release_mismatch", message="市场发布记录缺少插件包来源地址")
    catalog_published_at = (
        str(release.get("created_at") or release.get("published_at") or "").strip() or None
    )
    bound = payload.model_copy(update={
        "version": str(payload.version or "").strip(),
        # Callers may omit the channel; the matched row decides it.
        "channel": str(release.get("channel") or "stable").strip(),
        "package_sha256": authoritative_hash,
        "payload_hash": catalog_payload_hash,
        "canonical_package_url": catalog_package_url,
        "published_at": catalog_published_at,
    })
    return bound, release


async def _execute_install(task_id: str, payload: MarketInstallRequest) -> None:
    """Asynchronously download, validate, and install/upgrade, design section 3.4.

    payload.mode selects _do_install or _do_upgrade; the latter distinguishes
    upgrades requiring version advancement from reinstall allowing unchanged versions.
    Normalize structured failures into _TaskError, ultimately populating task
    error_code for frontend recognition.
    """

    task = _tasks[task_id]
    started_at = time.monotonic()
    log_ctx: dict[str, Any] = {
        "task_id": task_id,
        "mode": payload.mode,
        "plugin_id": payload.plugin_id or "",
        "version": payload.version or "",
        "package_sha256_check": "skipped",
    }

    try:
        _raise_if_task_cancel_requested(task)
        _set_task_stage(
            task, status="pending", stage="pending", progress=0.0,
            message="正在核对市场发布信息...",
        )
        preferences, _ = await asyncio.to_thread(load_preferences)
        warmup = asyncio.create_task(
            _warm_package_routes(payload.canonical_package_url or payload.package_url, preferences),
            name=f"market-route-warmup-{task_id}",
        )
        try:
            payload, market_release = await _bind_market_package_hash(payload)
        except _TaskError:
            _raise_if_task_cancel_requested(task)
            raise
        finally:
            # Connections opened while the catalogue answered are pooled;
            # one still connecting is not worth delaying the download for.
            await _cancel_and_wait(warmup)
        # A GitHub release is fetched from its catalogue URL over the routes
        # the saved download preferences choose; anything else as requested.
        if is_github_release(payload.canonical_package_url or ""):
            payload = payload.model_copy(update={"package_url": payload.canonical_package_url})
            task["_download_route"] = _DownloadRoute(
                candidates=tuple(download_candidates(payload.package_url, preferences)),
                direct_fallback=preferences.mode == "specified",
                deadline=time.monotonic() + _DOWNLOAD_TOTAL_TIMEOUT,
            )
        _raise_if_task_cancel_requested(task)
        if payload.mode in ("install", "override_builtin"):
            await _do_install(task, payload, log_ctx)
        elif payload.mode == "upgrade":
            await _do_upgrade(task, payload, log_ctx, market_release=market_release)
        elif payload.mode == "reinstall":
            await _do_upgrade(
                task, payload, log_ctx,
                record_as_reinstall=True, market_release=market_release,
            )
        else:  # pragma: no cover — Pydantic Literal already enforces this
            raise _TaskError(
                code="invalid_mode",
                message=f"unknown mode: {payload.mode}",
            )
    except _TaskCancelled as exc:
        _finalize_task_cancelled(task, exc, started_at, log_ctx)
    except _TaskError as exc:
        _finalize_task_failure(task, exc, started_at, log_ctx)
    except Exception as exc:
        logger.exception(
            "Market install task {} hit unexpected error: {}",
            task_id,
            exc,
        )
        _finalize_task_failure(
            task,
            _TaskError(code="internal_error", message=str(exc)),
            started_at,
            log_ctx,
        )
    else:
        _finalize_task_success(task, started_at, log_ctx)
        _record_market_download_best_effort(payload, task_id)
        await _report_market_install_best_effort(payload, task)


# ─── Task error / finalisers ─────────────────────────────────────────


@dataclasses.dataclass
class _TaskError(Exception):
    """Bridge-internal structured error.

    Carries a stable ``code`` so the front-end can reliably switch on
    error type (R10.1) plus a human-readable ``message`` to surface in
    Chinese UI. ``http_status`` is currently unused but kept for the
    rare case where a synchronous endpoint wants to translate the same
    error to an HTTP response.
    """

    code: str
    message: str
    http_status: int | None = None
    details: dict[str, Any] | None = None
    retryable: bool | None = None

    def __post_init__(self) -> None:
        super().__init__(self.code, self.message)


class _TaskCancelled(_TaskError):
    """Raised at safe checkpoints after a user requests cancellation."""


def _finalize_task_success(
    task: dict[str, Any],
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    """Mark task completed and emit one structured info log line."""

    duration_ms = int((time.monotonic() - started_at) * 1000)
    task["status"] = "completed"
    task["stage"] = "completed"
    task["progress"] = 1.0
    task["completed_at"] = time.time()
    if not task.get("message"):
        task["message"] = "完成"
    logger.info(
        "market_install_task outcome=success task_id={} mode={} plugin_id={} "
        "version={} duration_ms={} package_sha256_check={}",
        log_ctx.get("task_id", ""),
        log_ctx.get("mode", ""),
        log_ctx.get("plugin_id", ""),
        log_ctx.get("version", ""),
        duration_ms,
        log_ctx.get("package_sha256_check", "skipped"),
    )


def _finalize_task_failure(
    task: dict[str, Any],
    err: _TaskError,
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    """Mark task failed and emit one structured error log line."""

    duration_ms = int((time.monotonic() - started_at) * 1000)
    task["status"] = "failed"
    task["stage"] = task.get("stage") or "failed"
    task["progress"] = task.get("progress", 0.0)
    task["error"] = err.message
    task["error_code"] = err.code
    task["error_details"] = err.details
    task["retryable"] = err.retryable
    task["completed_at"] = time.time()
    task["message"] = _human_message_for(err.code) or err.message
    logger.error(
        "market_install_task outcome=failed task_id={} mode={} plugin_id={} "
        "version={} duration_ms={} error_code={} package_sha256_check={} message={}",
        log_ctx.get("task_id", ""),
        log_ctx.get("mode", ""),
        log_ctx.get("plugin_id", ""),
        log_ctx.get("version", ""),
        duration_ms,
        err.code,
        log_ctx.get("package_sha256_check", "skipped"),
        err.message,
    )


def _finalize_task_cancelled(
    task: dict[str, Any],
    err: _TaskCancelled,
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    """Mark a cooperatively cancelled task as terminal without reporting failure."""

    duration_ms = int((time.monotonic() - started_at) * 1000)
    task["status"] = "canceled"
    task["stage"] = "canceled"
    task["completed_at"] = time.time()
    task["error"] = None
    task["error_code"] = err.code
    task["message"] = err.message
    logger.info(
        "market_install_task outcome=cancelled task_id={} mode={} plugin_id={} "
        "version={} duration_ms={}",
        log_ctx.get("task_id", ""),
        log_ctx.get("mode", ""),
        log_ctx.get("plugin_id", ""),
        log_ctx.get("version", ""),
        duration_ms,
    )


_HUMAN_MESSAGES: dict[str, str] = {
    "upgrade_rollback_completed": "升级失败，已回滚到旧版本",
    "upgrade_rollback_incomplete": "升级失败，回滚未完整完成，请检查插件状态",
    "plugin_not_installed_for_upgrade": "该插件未安装，无法升级",
    "version_already_at_target": "当前已是目标版本",
    "lock_write_failed": "安装记录写入失败",
    "market_list_fetch_failed": "无法连接到 Market",
    "download_failed": "下载失败",
    "package_size_exceeded": "插件包超过大小限制",
    "download_timeout": "插件包下载超时",
    "download_network_error": "下载插件包时网络连接失败",
    "download_http_error": "插件下载服务器返回错误",
    "insufficient_disk_space": "磁盘空间不足，无法保存插件包",
    "download_write_failed": "无法将插件包保存到磁盘",
    "package_hash_mismatch": "插件包校验失败",
    "install_failed": "安装失败，已清理临时文件",
    "override_rollback_completed": "内置插件升级失败，已恢复内置版本",
    "override_rollback_incomplete": "内置插件升级失败，回滚未完整完成，请检查插件状态",
    "override_source_changed": "插件来源已变化，请刷新后重试",
    "override_start_failed": "Market 版本启动失败，已尝试恢复内置版本",
    "market_release_mismatch": "安装请求与市场发布记录不一致，请刷新市场页面后重试",
    "market_catalog_unavailable": "暂时无法核对市场发布信息，请稍后重试",
    "market_catalog_not_configured": "未配置插件市场地址",
}


def _human_message_for(code: str) -> str:
    return _HUMAN_MESSAGES.get(code, "")


def _set_task_stage(
    task: dict[str, Any],
    *,
    status: str,
    stage: str,
    progress: float,
    message: str,
) -> None:
    task["status"] = status
    task["stage"] = stage
    task["progress"] = max(0.0, min(1.0, progress))
    task["message"] = message


def _raise_if_task_cancel_requested(task: dict[str, Any]) -> None:
    if task.get("cancel_requested"):
        raise _TaskCancelled(code="install_cancelled", message="安装已取消")


# ─── install / upgrade flows ─────────────────────────────────────────


def _with_market_operation_status(
    result: dict[str, object],
    *,
    operation: Literal["install", "upgrade", "override_builtin"],
    restarted: bool,
    rollback_status: str,
) -> dict[str, object]:
    normalized = {
        **result,
        "operation": operation,
        "restarted": restarted,
        "rollback_status": rollback_status,
    }
    install_result = normalized.get("install")
    if isinstance(install_result, dict):
        normalized["install"] = {
            **install_result,
            "operation": operation,
            "restarted": restarted,
            "rollback_status": rollback_status,
        }
    return normalized


async def _do_install(
    task: dict[str, Any],
    payload: MarketInstallRequest,
    log_ctx: dict[str, Any],
) -> None:
    """Install a fresh market plugin (mode=install).

    Reuses the original download → verify → ``upload_and_install`` path
    but threads the v2 fields (``channel`` / ``published_at``) through
    to the lock record.
    """

    install_source_manager = get_install_source_manager()
    if install_source_manager is not None and bool(
        getattr(install_source_manager, "is_degraded", False)
    ):
        raise _TaskError(
            code="install_source_read_only",
            message="Market installation requires a writable install-source lock",
            http_status=503,
        )

    _set_task_stage(
        task,
        status="downloading",
        stage="download",
        progress=0.1,
        message="正在下载插件包...",
    )

    package_path: Path | None = None
    try:
        package_path, effective_package_url = _download_package_result(
            await _download_package(payload.package_url, task),
            payload.package_url,
        )
    except _TaskCancelled:
        raise
    except Exception as exc:
        _raise_if_task_cancel_requested(task)
        raise _download_task_error(exc) from exc

    try:
        _raise_if_task_cancel_requested(task)
        try:
            _set_task_stage(
                task,
                status="verifying",
                stage="verify",
                progress=0.7,
                message="正在校验文件完整性...",
            )
            package_path, sha_check = await _verify_downloaded_package_with_fallback(
                effective_package_url,
                package_path,
                payload.package_sha256,
                task,
            )
        except _DownloadAttemptError as exc:
            _raise_if_task_cancel_requested(task)
            raise _download_task_error(exc) from exc
        except ValueError as exc:
            _raise_if_task_cancel_requested(task)
            raise _TaskError(code="package_hash_mismatch", message=str(exc)) from exc
        log_ctx["package_sha256_check"] = sha_check
        _raise_if_task_cancel_requested(task)

        _set_task_stage(
            task,
            status="installing",
            stage="install",
            progress=0.8,
            message="正在安装插件...",
        )

        filename = _extract_filename(payload.package_url)
        operation: Literal["install", "override_builtin"] = (
            "override_builtin" if payload.mode == "override_builtin" else "install"
        )
        market_override = _build_market_override(payload, mode=operation)

        try:
            cli_service = await get_plugin_cli_service()
            result = await cli_service.upload_and_install(
                filename=filename,
                package_path=str(package_path),
                on_conflict=payload.on_conflict,
                install_source_override=market_override,
            )
        except InstallSourceError as exc:
            if exc.code == "lock_write_failed":
                raise _TaskError(
                    code="lock_write_failed",
                    message=str(exc.message),
                ) from exc
            raise _TaskError(code="internal_error", message=str(exc.message)) from exc
        except SourceSwitchError as exc:
            task["rollback"] = exc.as_payload()
            raise _TaskError(code=exc.code, message=str(exc)) from exc
        except ServerDomainError as exc:
            raise _TaskError(
                code=exc.code.lower(),
                message=exc.message,
                http_status=exc.status_code,
            ) from exc
        except Exception as exc:
            raise _TaskError(code="install_failed", message=str(exc)) from exc
    finally:
        _cleanup_download_file(package_path)

    _post_install_payload_check(payload, result)
    unpack_result = result.get("unpack") if isinstance(result, dict) else None
    install_result = result.get("install") if isinstance(result, dict) else None
    restarted = bool(
        (unpack_result.get("restarted") if isinstance(unpack_result, dict) else False)
        or (install_result.get("restarted") if isinstance(install_result, dict) else False)
    )
    result = _with_market_operation_status(
        result,
        operation=operation,
        restarted=restarted,
        rollback_status="not_needed",
    )

    task["progress"] = 1.0
    task["message"] = "安装成功"
    task["result"] = result

    if isinstance(result, dict) and "install_source_warning" in result:
        task["install_source_warning"] = result["install_source_warning"]


@serialized_plugin_operation
async def _replace_market_plugin_transaction(
    *,
    manager: InstallSourceManager,
    expected_plugin_id: str,
    original_entry: LockEntry,
    original_entry_fingerprint: tuple[object, ...],
    installed_package_id: str,
    plugin_dir: Path,
    layout: PluginLayout,
    install_new: Callable[[], Awaitable[dict[str, object]]],
    additional_targets: tuple[Path, ...] = (),
    preserve_targets: tuple[Path, ...] = (),
    validate_channel_specific: Callable[[], Awaitable[None]] | None = None,
    on_rollback_start: Callable[[], None] | None = None,
    manual_snapshot_sha256: str = "",
    rollback_install_source: Callable[[], Awaitable[bool]] | None = None,
) -> ReplacePluginResult:
    """Revalidate and replace under the shared plugin filesystem lock."""
    reload_install_source = getattr(manager, "load", None)
    if callable(reload_install_source):
        await asyncio.to_thread(reload_install_source)
    active_entry = _find_active_user_entry(manager, expected_plugin_id)
    original_is_manual = is_manual_takeover_entry(original_entry)
    if active_entry is None or (
        active_entry.plugin_id != original_entry.plugin_id
        or active_entry.directory_name != original_entry.directory_name
        or (
            not original_is_manual
            and (getattr(active_entry, "package_id", "") or active_entry.plugin_id)
            != installed_package_id
        )
        or _market_entry_fingerprint(active_entry) != original_entry_fingerprint
    ):
        raise _TaskError(
            code="plugin_upgrade_plan_changed",
            message="plugin installation changed while the package was downloading",
            http_status=409,
        )
    if original_is_manual:
        live_snapshot = await asyncio.to_thread(
            manual_takeover_snapshot_sha256,
            entry=active_entry,
            target_dir=plugin_dir,
        )
        if not manual_snapshot_sha256 or not secrets.compare_digest(
            manual_snapshot_sha256,
            live_snapshot,
        ):
            raise _TaskError(
                code="manual_takeover_plan_changed",
                message="manual plugin changed after takeover confirmation",
                http_status=409,
            )

        async def validate_manual_backup(backup_dir: Path) -> None:
            staged_snapshot = await asyncio.to_thread(
                manual_takeover_snapshot_sha256,
                entry=active_entry,
                target_dir=backup_dir,
            )
            if not secrets.compare_digest(
                manual_snapshot_sha256,
                staged_snapshot,
            ):
                raise ServerDomainError(
                    code="MANUAL_TAKEOVER_PLAN_CHANGED",
                    message="manual plugin changed while it was being stopped",
                    status_code=409,
                )

    else:
        validate_manual_backup = None
    # Before anything changes: a grant record without a source yet is bound
    # to the source of the entry validated above (not looked up again), so
    # the Market source recorded for the new package is a source change
    # rather than a first binding. A failed save, or an incomplete entry with
    # a source-less grant, stops the replacement here, unchanged.
    try:
        await asyncio.to_thread(
            bind_entry_permission_source, active_entry.plugin_id, active_entry
        )
    except ServerDomainError as exc:
        raise _TaskError(
            code=exc.code.lower(),
            message=exc.message,
            http_status=exc.status_code,
        ) from exc
    result = await replace_plugin(
        layout=layout,
        install_new=install_new,
        additional_targets=additional_targets,
        preserve_targets=preserve_targets,
        validate_backup=validate_manual_backup,
        validate_channel_specific=validate_channel_specific,
        on_rollback_start=on_rollback_start,
        # On rollback the previous entry goes back before the old plugin
        # restarts, so it starts under its own source.
        restore_source_before_restart=rollback_install_source,
    )
    await notify_install_committed_async(result.install_result)
    return result


def _find_active_user_entry(manager: Any, plugin_ref: str) -> LockEntry | None:
    """Use the broad user-candidate lookup while preserving test adapters."""

    finder = getattr(manager, "find_active_user_entry", None)
    if callable(finder):
        return finder(plugin_ref)
    market_finder = getattr(manager, "find_active_market_entry", None)
    return market_finder(plugin_ref) if callable(market_finder) else None


def _market_entry_fingerprint(entry: object) -> tuple[object, ...]:
    """Identify the exact lock snapshot an upgrade was planned against."""
    source_detail = getattr(entry, "source_detail", None)
    return (
        getattr(entry, "root_id", ""),
        getattr(entry, "channel", ""),
        getattr(entry, "directory_name", ""),
        getattr(entry, "plugin_id", ""),
        getattr(entry, "package_id", ""),
        getattr(entry, "installed_at", ""),
        getattr(entry, "updated_at", ""),
        getattr(entry, "removed", False),
        getattr(source_detail, "version", ""),
        getattr(source_detail, "package_sha256", ""),
    )


async def _do_upgrade(
    task: dict[str, Any],
    payload: MarketInstallRequest,
    log_ctx: dict[str, Any],
    *,
    record_as_reinstall: bool = False,
    market_release: dict[str, Any] | None = None,
) -> None:
    """Replace an installed Market plugin through the shared file transaction.

    Market owns artifact download, hash verification and source provenance.
    The shared replacement module owns stop, backup, deployment, restart and
    directory rollback, exactly as it does for locally imported packages.
    ``market_release`` is the catalogue row already bound by the task; when
    absent the builtin override check fetches it.
    """

    requested_plugin_id = payload.plugin_id or ""
    expected_plugin_id = payload.expected_plugin_toml_id or requested_plugin_id

    _raise_if_task_cancel_requested(task)

    mgr = get_install_source_manager()
    if mgr is None:
        raise _TaskError(
            code="plugin_not_installed_for_upgrade",
            message="install source manager not initialised",
        )
    if bool(getattr(mgr, "is_degraded", False)):
        raise _TaskError(
            code="install_source_read_only",
            message="Market upgrade requires a writable install-source lock",
            http_status=503,
        )

    entry = _find_active_user_entry(mgr, expected_plugin_id)
    if entry is None:
        raise _TaskError(
            code="plugin_not_installed_for_upgrade",
            message=f"plugin {expected_plugin_id!r} has no active market lock entry",
            http_status=400,
        )
    manual_takeover = is_manual_takeover_entry(entry)
    if not manual_takeover and getattr(entry, "channel", "market") != "market":
        raise _TaskError(
            code="plugin_replacement_source_unsupported",
            message="only Market or confirmed manual plugins can be replaced",
            http_status=409,
        )
    manual_snapshot_sha256 = str(
        getattr(payload, "verified_manual_snapshot_sha256", None) or ""
    ).strip()
    if manual_takeover and not manual_snapshot_sha256:
        raise _TaskError(
            code="manual_takeover_confirmation_required",
            message="manual takeover requires bound confirmation",
            http_status=409,
        )
    installed_plugin_id = entry.plugin_id
    entry_fingerprint = _market_entry_fingerprint(entry)

    path_policy = PluginCliPathPolicy.from_settings()
    plugin_dir = (path_policy.user_plugins_root / entry.directory_name).resolve()
    builtin_manifest = path_policy.builtin_plugins_root / installed_plugin_id / "plugin.toml"
    builtin_plugin_id = await asyncio.to_thread(_read_plugin_toml_id, builtin_manifest)
    continues_builtin_override = builtin_plugin_id == installed_plugin_id
    authoritative_release: dict[str, object] | None = None
    if continues_builtin_override:
        try:
            if market_release is None:
                authoritative_release = await _fetch_authoritative_market_override_release(payload)
            else:
                authoritative_release = _market_override_release_evidence(payload, market_release)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            raise _TaskError(
                code=str(detail.get("code") or "market_catalog_unavailable"),
                message=str(detail.get("message") or exc.detail),
                http_status=exc.status_code,
            ) from exc
    package_path: Path | None = None
    try:
        _set_task_stage(
            task,
            status="downloading",
            stage="download",
            progress=0.1,
            message="正在下载新版本...",
        )
        try:
            package_path, effective_package_url = _download_package_result(
                await _download_package(payload.package_url, task),
                payload.package_url,
            )
        except _TaskCancelled:
            raise
        except Exception as exc:
            _raise_if_task_cancel_requested(task)
            raise _download_task_error(exc) from exc

        _raise_if_task_cancel_requested(task)
        try:
            _set_task_stage(
                task,
                status="verifying",
                stage="verify",
                progress=0.7,
                message="正在校验文件完整性...",
            )
            package_path, sha_check = await _verify_downloaded_package_with_fallback(
                effective_package_url,
                package_path,
                payload.package_sha256,
                task,
            )
        except _DownloadAttemptError as exc:
            _raise_if_task_cancel_requested(task)
            raise _download_task_error(exc) from exc
        except ValueError as exc:
            _raise_if_task_cancel_requested(task)
            raise _TaskError(code="package_hash_mismatch", message=str(exc)) from exc
        log_ctx["package_sha256_check"] = sha_check
        _raise_if_task_cancel_requested(task)

        try:
            inspected = await asyncio.to_thread(_inspect_package_sync, package_path)
        except Exception as exc:
            raise _TaskError(code="install_failed", message=str(exc)) from exc
        _raise_if_task_cancel_requested(task)
        package_id = str(inspected.package_id).strip()
        if (
            not package_id
            or package_id in {".", ".."}
            or "/" in package_id
            or "\\" in package_id
        ):
            raise _TaskError(code="install_failed", message=f"invalid package id: {package_id!r}")

        installed_package_id = (
            package_id
            if manual_takeover
            else getattr(entry, "package_id", "") or installed_plugin_id
        )
        if not manual_takeover and package_id != installed_package_id:
            raise _TaskError(
                code="package_id_change",
                message=(
                    "plugin identity mismatch: package id changes are not supported during replacement: "
                    f"installed={installed_package_id!r} incoming={package_id!r}"
                ),
            )
        market_override = _build_market_override(
            payload,
            mode="reinstall" if record_as_reinstall else "upgrade",
            directory_name=entry.directory_name,
        )
        if authoritative_release is not None:
            market_detail = market_override["market_detail"]
            market_detail.update(authoritative_release)
            market_detail["expected_plugin_toml_id"] = payload.expected_plugin_toml_id

        source_write_attempted = False
        source_restored = True

        async def install_new() -> dict[str, object]:
            nonlocal source_write_attempted
            source_write_attempted = True
            cli_service = await get_plugin_cli_service()
            return await cli_service.upload_and_install(
                filename=_extract_filename(payload.package_url),
                package_path=str(package_path),
                on_conflict="fail",
                install_source_override=market_override,
                _preserve_autostart_plugin_id=installed_plugin_id,
                _analyze_after_commit=False,
            )

        async def rollback_install_source() -> bool:
            nonlocal source_restored
            restore_source = getattr(mgr, "restore_entry_for_rollback", None)
            if not source_write_attempted or not callable(restore_source):
                return source_restored
            try:
                await asyncio.to_thread(restore_source, entry)
            except Exception as restore_exc:
                source_restored = False
                logger.error(
                    "market install source rollback failed plugin_id={} err={}",
                    installed_plugin_id,
                    restore_exc,
                )
            return source_restored

        async def validate_channel_specific() -> None:
            if continues_builtin_override:
                from plugin.server.application.plugins.lifecycle_service import (
                    plugin_registry_service,
                )

                await plugin_registry_service.validate_plugin_runtime_source(
                    plugin_id=installed_plugin_id,
                    config_path=plugin_dir / "plugin.toml",
                )

        def mark_rollback_running() -> None:
            _set_task_stage(
                task,
                status="installing",
                stage="rollback",
                progress=0.9,
                message="安装失败，正在回滚...",
            )
            task["rollback"] = {
                "prepared": True,
                "restored": False,
                "running": True,
            }

        # Last cancellable point: everything below hands the plugin directory
        # to the shared replacement transaction, which owns stop/backup/deploy/
        # restart. Cancelling mid-transaction would mean tearing down a partly
        # written install, so the cancel endpoint rejects the ``replace`` stage.
        _raise_if_task_cancel_requested(task)
        _set_task_stage(
            task,
            status="installing",
            stage="replace",
            progress=0.8,
            message="正在写入新版本...",
        )
        task["rollback"] = {"prepared": True, "restored": False}
        try:
            replacement = await _replace_market_plugin_transaction(
                manager=mgr,
                expected_plugin_id=expected_plugin_id,
                original_entry=entry,
                original_entry_fingerprint=entry_fingerprint,
                installed_package_id=installed_package_id,
                plugin_dir=plugin_dir,
                layout=resolve_plugin_layout(installed_plugin_id, plugin_dir),
                install_new=install_new,
                validate_channel_specific=validate_channel_specific,
                on_rollback_start=mark_rollback_running,
                manual_snapshot_sha256=manual_snapshot_sha256,
                rollback_install_source=rollback_install_source,
            )
        except ReplacePluginError as exc:
            rollback_ok = exc.rollback_status == "completed" and source_restored
            cause_code = (
                exc.cause.code
                if isinstance(exc.cause, (InstallSourceError, ServerDomainError))
                else None
            )
            cause_message = (
                str(exc.cause.message)
                if isinstance(exc.cause, (InstallSourceError, ServerDomainError))
                else str(exc.cause)
            )
            task["rollback"] = {
                "prepared": True,
                "restored": rollback_ok,
                "running": False,
                "cause_code": cause_code,
            }
            raise _TaskError(
                code=(
                    cause_code
                    if rollback_ok and cause_code is not None
                    else "upgrade_rollback_completed"
                    if rollback_ok
                    else "upgrade_rollback_incomplete"
                ),
                message=(
                    f"升级失败已回滚: {cause_message}"
                    if rollback_ok
                    else f"升级失败且回滚未完整完成: {cause_message}"
                ),
            ) from exc
        except Exception:
            # Anything else is raised before the transaction changes a file
            # (plan changed, grants could not be bound, replacement
            # pre-checks), or by the post-commit notification, which runs no
            # rollback either: there is no rollback to report.
            task["rollback"] = None
            raise

        result = _with_market_operation_status(
            replacement.install_result,
            operation="upgrade",
            restarted=replacement.restarted,
            rollback_status=replacement.rollback_status,
        )
        task["rollback"] = {
            "prepared": True,
            "backup_dir": str(replacement.backup_dir),
            "restored": False,
        }

        task["progress"] = 1.0
        task["stage"] = "completed"
        task["message"] = "升级成功"
        task["result"] = result

        if isinstance(result, dict) and "install_source_warning" in result:
            task["install_source_warning"] = result["install_source_warning"]
    finally:
        _cleanup_download_file(package_path)


def _build_market_override(
    payload: MarketInstallRequest,
    *,
    mode: str,
    directory_name: str | None = None,
) -> dict[str, Any]:
    """Construct the ``install_source_override`` dict for upload_and_install.

    Caller's ``package_sha256`` is passed through verbatim — the CLI
    service will re-hash and overwrite it with the actual value, but
    for v1 lock entries that legitimately omit the field we want the
    caller-provided value to win when present.
    """

    override = {
        "channel": "market",
        "mode": mode,
        "market_detail": {
            "plugin_market_id": payload.plugin_id or "",
            "version": payload.version or "",
            "package_url": getattr(payload, "canonical_package_url", None) or payload.package_url,
            "channel": payload.channel or "stable",
            "package_sha256": (payload.package_sha256 or "").lower(),
            "payload_hash": payload.payload_hash,
            "published_at": payload.published_at or _utc_iso_now(),
            # v2 (Option C): identity check — passed through to PluginCliService
            # which compares it against the unpacked plugin.toml id.
            "expected_plugin_toml_id": payload.expected_plugin_toml_id,
        },
    }
    if mode == "override_builtin" and payload.verified_builtin_manifest_sha256:
        override["override_confirmation"] = {
            "builtin_manifest_sha256": payload.verified_builtin_manifest_sha256,
        }
    verified_manual_snapshot_sha256 = str(
        getattr(payload, "verified_manual_snapshot_sha256", None) or ""
    ).strip()
    if mode in {"upgrade", "reinstall"} and verified_manual_snapshot_sha256:
        # Internal evidence only: market_install strips caller-provided values
        # and sets this after rebuilding the exact manual takeover plan.
        override["manual_takeover_snapshot_sha256"] = verified_manual_snapshot_sha256
    if directory_name:
        override["directory_name"] = directory_name
    return override


def _verify_sha256_file(
    path: Path,
    expected_hash: str | None,
) -> Literal["passed", "mismatch"]:
    """Verify sha256 from a downloaded file; raise ValueError on mismatch."""

    raw = _normalize_required_sha256(expected_hash)

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if actual != raw:
        raise ValueError(
            f"SHA256 校验失败\n  期望: {raw}\n  实际: {actual}"
        )
    return "passed"


def _verify_sha256(
    content: bytes,
    expected_hash: str | None,
    task: dict[str, Any],
) -> Literal["passed", "mismatch"]:
    """Verify sha256; raise ValueError on missing, invalid, or mismatch.

    Returns the structured-log status string for ``log_ctx``.
    """

    raw = _normalize_required_sha256(expected_hash)

    _set_task_stage(
        task,
        status="verifying",
        stage="verify",
        progress=0.7,
        message="正在校验文件完整性...",
    )

    actual = hashlib.sha256(content).hexdigest().lower()
    if actual != raw:
        raise ValueError(
            f"SHA256 校验失败\n  期望: {raw}\n  实际: {actual}"
        )
    return "passed"


def _post_install_payload_check(
    payload: MarketInstallRequest,
    result: Any,
) -> None:
    """Best-effort payload_hash double-check after a successful install.

    Mismatch is logged but does not fail the install — Market's
    ``payload_hash`` may legitimately drift from the unpacked
    ``[payload].hash`` under archive normalisation.
    """

    if not payload.payload_hash or not isinstance(result, dict):
        return
    install_block = result.get("install") or {}
    installed_payload_hash = install_block.get("payload_hash") or ""
    if (
        installed_payload_hash
        and installed_payload_hash.lower() != payload.payload_hash.lower()
    ):
        logger.warning(
            "Payload hash mismatch after install: expected={}, got={}",
            payload.payload_hash,
            installed_payload_hash,
        )


def _utc_iso_now() -> str:
    """Current UTC time in ISO 8601 with microsecond precision and ``Z`` suffix."""

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _DownloadAttemptError(ValueError):
    """Download failure with a stable category and explicit retry policy."""

    def __init__(
        self, message: str, *, code: str = "download_failed",
        details: dict[str, Any] | None = None, retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details
        self.retryable = retryable


def _download_task_error(exc: Exception) -> _TaskError:
    if isinstance(exc, _DownloadAttemptError):
        return _TaskError(
            code=exc.code, message=str(exc), details=exc.details,
            retryable=exc.retryable,
        )
    return _TaskError(code="download_failed", message=str(exc))


def _retry_from_github_direct(task: dict[str, Any], *, after_hash_mismatch: bool) -> bool:
    """Whether to retry a failed or mismatched download straight from GitHub.

    A routed download is retried once as a plain GitHub download within the
    same deadline: after a hash mismatch always, after a failure only when a
    specified mirror was chosen (auto mode already raced GitHub itself). An
    unrouted download is not a GitHub release and is never retried, nor is
    one whose deadline has passed. A retry switches the task's route to
    GitHub direct.
    """
    route: _DownloadRoute | None = task.get("_download_route")
    if route is None or route.deadline <= time.monotonic():
        return False
    retry = bool(route.candidates) if after_hash_mismatch else route.direct_fallback
    if retry:
        task["_download_route"] = route.direct_only()
    return retry


def _prepare_direct_github_fallback(task: dict[str, Any], message: str) -> None:
    """Reset task progress before retrying a failed proxy via GitHub direct."""

    task["downloaded_bytes"] = 0
    task["total_bytes"] = None
    task["progress"] = 0.1
    task["message"] = message


async def _verify_downloaded_package_with_fallback(
    url: str,
    package_path: Path,
    expected_hash: str,
    task: dict[str, Any],
) -> tuple[Path, Literal["passed", "mismatch"]]:
    """Verify a package and retry one routed mismatch via GitHub direct."""

    expected_hash = _normalize_required_sha256(expected_hash)
    verification_task = asyncio.create_task(
        asyncio.to_thread(
            _verify_sha256_file,
            package_path,
            expected_hash,
        )
    )
    try:
        return package_path, await asyncio.shield(verification_task)
    except asyncio.CancelledError:
        await _wait_for_verification_task(verification_task)
        _cleanup_download_file(package_path)
        raise
    except ValueError:
        if not _retry_from_github_direct(task, after_hash_mismatch=True):
            raise
        _cleanup_download_file(package_path)
        logger.warning(
            "[market-download] package hash mismatch; retrying direct GitHub origin={}",
            _safe_url_log_origin(url),
        )
        _prepare_direct_github_fallback(
            task,
            "镜像下载内容校验失败，正在通过 GitHub 直连重试...",
        )
        try:
            direct_path = await _download_package_once(url, task)
        except _TaskCancelled:
            raise
        except _DownloadAttemptError:
            raise
        except Exception as exc:
            raise _DownloadAttemptError(str(exc)) from exc
        verification_task = asyncio.create_task(
            asyncio.to_thread(
                _verify_sha256_file,
                direct_path,
                expected_hash,
            )
        )
        try:
            sha_check = await asyncio.shield(verification_task)
        except asyncio.CancelledError:
            await _wait_for_verification_task(verification_task)
            _cleanup_download_file(direct_path)
            raise
        except Exception:
            _cleanup_download_file(direct_path)
            raise
        return direct_path, sha_check


async def _wait_for_verification_task(verification_task: asyncio.Task[Any]) -> None:
    """Wait for a cancelled verification worker before deleting its file.

    ``asyncio.to_thread`` cancellation leaves the worker thread running.  The
    SHA-256 verifier keeps the package file open, so especially on Windows the
    caller must wait for it to close the handle before unlinking the package.
    """

    while not verification_task.done():
        try:
            await asyncio.shield(verification_task)
        except asyncio.CancelledError:
            # Preserve the original cancellation after the worker has exited;
            # a repeated cancellation must not let cleanup race the file handle.
            continue
        except Exception:
            # The worker is done. Its result is irrelevant because cancellation
            # takes precedence for the request being cleaned up.
            break


def _download_package_result(
    result: Path | tuple[Path, str],
    requested_url: str,
) -> tuple[Path, str]:
    """Normalize a package result, including the URL that supplied its bytes."""

    if isinstance(result, tuple):
        return result
    return result, requested_url


async def _download_package(url: str, task: dict[str, Any]) -> tuple[Path, str]:
    """Download a package, retrying a failed routed proxy via GitHub direct."""

    try:
        return await _download_package_once(url, task), url
    except _DownloadAttemptError as exc:
        if not exc.retryable:
            raise
        if not _retry_from_github_direct(task, after_hash_mismatch=False):
            raise
        logger.warning(
            "[market-download] proxy failed; retrying direct GitHub origin={}",
            _safe_url_log_origin(url),
        )
        _prepare_direct_github_fallback(
            task,
            "镜像下载失败，正在通过 GitHub 直连重试...",
        )
        return await _download_package_once(url, task), url


async def _download_package_once(url: str, task: dict[str, Any]) -> Path:
    _raise_if_task_cancel_requested(task)
    httpx = await ensure_httpx()
    started_at = time.monotonic()
    directory = (
        PluginCliPathPolicy.from_settings().package_artifacts_root / ".downloads"
    )

    def progress(received: int, total: int | None) -> None:
        task["downloaded_bytes"] = received
        task["total_bytes"] = total
        if received == 0:
            return
        if total:
            task["progress"] = 0.1 + received / total * 0.6
            task["message"] = (
                f"正在下载: {_format_bytes(received)} / {_format_bytes(total)}"
            )
        else:
            task["progress"] = min(0.65, task.get("progress", 0.1) + 0.01)
            task["message"] = f"正在下载: {_format_bytes(received)}"

    try:
        route: _DownloadRoute | None = task.get("_download_route")
        # An unrouted download (not a GitHub release) gets its own budget.
        deadline = route.deadline if route is not None else started_at + _DOWNLOAD_TOTAL_TIMEOUT
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PackageDownloadDeadline("Package download total deadline expired")
        # A direct retry and an unrouted URL are both fetched as requested.
        routes = route.candidates if route and route.candidates else download_candidates(
            url, DownloadPreferences(mode="direct"),
        )
        return await download_package(
            routes, directory, maximum_bytes=_DOWNLOAD_MAX_BYTES,
            total_timeout=remaining, report_progress=progress,
            report_route=lambda source_id: task.update(active_sources=[source_id]),
            check_cancelled=lambda: _raise_if_task_cancel_requested(task),
        )
    except httpx.HTTPStatusError as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-download] request failed "
            "category={} status={} request_id={} elapsed_ms={} origin={}",
            _market_download_http_failure_category(exc.response.status_code),
            exc.response.status_code,
            _safe_market_request_id(exc.response.headers.get("x-request-id")),
            elapsed_ms,
            _safe_url_log_origin(url),
        )
        raise _DownloadAttemptError(
            f"下载失败: HTTP {exc.response.status_code}", code="download_http_error",
            details={"http_status": exc.response.status_code},
        ) from exc
    except httpx.TimeoutException as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-download] request failed "
            "category=timeout status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            elapsed_ms,
            _safe_url_log_origin(url),
        )
        raise _DownloadAttemptError("下载超时", code="download_timeout") from exc
    except httpx.RequestError as exc:
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-download] request failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _market_auth_network_failure_category(exc),
            elapsed_ms,
            _safe_url_log_origin(url),
        )
        raise _DownloadAttemptError("下载网络错误", code="download_network_error") from exc
    except PackageDownloadDeadline as exc:
        # asyncio.timeout's total-duration cap differs from per-phase httpx.TimeoutException:
        # every phase may stay timely while the whole trickle download takes too long.
        # Catch separately and convert to _DownloadAttemptError; otherwise final generic handling
        # reraises, losing direct-GitHub retries and the user-facing download-timeout classification.
        elapsed_ms = max(0, round((time.monotonic() - started_at) * 1000))
        logger.warning(
            "[market-download] request failed "
            "category=total_timeout status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            elapsed_ms,
            _safe_url_log_origin(url),
        )
        raise _DownloadAttemptError("下载超时", code="download_timeout") from exc
    except PackageSizeExceeded as exc:
        raise _DownloadAttemptError(
            f"包文件过大: {exc.actual} bytes (最大 {exc.maximum} bytes)",
            code="package_size_exceeded",
            details={
                "actual_bytes": exc.actual, "maximum_bytes": exc.maximum,
                "size_source": exc.source,
            },
            retryable=False,
        ) from exc
    except PackageDownloadWriteError as exc:
        no_space = exc.error.errno == errno.ENOSPC or getattr(exc.error, "winerror", None) == 112
        raise _DownloadAttemptError(
            "磁盘空间不足，无法保存插件包" if no_space else "无法将插件包保存到磁盘",
            code="insufficient_disk_space" if no_space else "download_write_failed",
            retryable=False,
        ) from exc
    except TimeoutError as exc:
        raise _DownloadAttemptError("下载超时", code="download_timeout") from exc
    except OSError as exc:
        raise _DownloadAttemptError("下载网络错误", code="download_network_error") from exc
    except ValueError as exc:
        raise _DownloadAttemptError(str(exc)) from exc


def _format_bytes(value: int) -> str:
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.1f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value} B"


def _extract_filename(url: str) -> str:
    """Extract filenames from URLs."""
    from urllib.parse import urlparse, unquote
    path = urlparse(url).path
    name = unquote(path.rsplit("/", 1)[-1]) if "/" in path else "package.neko-plugin"
    # Ensure a valid suffix.
    if not any(name.endswith(s) for s in _ALLOWED_SUFFIXES):
        name = name + ".neko-plugin"
    return name
