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
    saved_pypi_choice,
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
    InstallTransactionError,
    InstallTransactionResult,
    is_manual_takeover_entry,
    manual_takeover_snapshot_sha256,
)
from plugin.server.application.plugins.source_switch import SourceSwitchError
from plugin.server.domain.errors import ServerDomainError
from plugin.settings import (
    MARKET_API_URL,
    MARKET_WEB_URL,
    NEKO_AUTH_CLIENT_ID,
    NEKO_AUTH_URL,
)

from ._market_upgrade_preview import MarketUpgradePreview

router = APIRouter(prefix="/market", tags=["market-bridge"])
logger = get_logger("server.routes.market_bridge")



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


# Re-export extracted Market Bridge helpers on the facade module for caller and monkeypatch compatibility.
from . import (
    _market_bridge_install as _market_bridge_install_mod,
    _market_bridge_oauth as _market_bridge_oauth_mod,
    _market_bridge_proxy as _market_bridge_proxy_mod,
)
from ._market_bridge_proxy import (
    _inspect_package_sync,
    _warm_package_routes,
    _cancel_and_wait,
    _normalize_required_sha256,
    get_bridge_token,
    _main_server_port,
    _is_loopback_host,
    market_uses_environment_proxy,
    market_client_options,
    _is_local_bridge_origin,
    _require_local_bridge_token_access,
    write_bridge_token_file,
    _issue_one_time_code,
    _cleanup_one_time_codes,
    _consume_one_time_code,
    _is_task_running,
    _cleanup_tasks,
    _plugin_config_roots,
    _read_plugin_toml_metadata,
    _read_plugin_toml_id,
    _CATALOG_RESPONSE_HEADERS,
    _proxy_market_catalog,
    _validated_submission_id,
    _authenticated_market_token,
    _email_unverified_response,
    _FEEDBACK_SESSION_HEADER,
    _FEEDBACK_SESSION_CHANGED_HEADER,
    _feedback_session,
    _current_feedback_session,
    _check_feedback_session,
    _proxy_market_authenticated,
    _proxy_market_conversation,
    _measure_github_proxy_sources,
    _MarketCatalogError,
    _MARKET_CATALOG_HTTP_STATUS,
    _market_release_request_error,
    _market_catalog_client,
    _select_market_release,
    _fetch_market_release,
    _market_override_release_evidence,
    _fetch_authoritative_market_override_release,
    _build_market_override_confirmation,
    _build_market_manual_takeover_confirmation,
    _project_market_source_detail,
    _OAUTH_CALLBACK_COPY,
    _preferred_oauth_callback_locale,
)
from ._market_bridge_oauth import (
    _verify_token,
    _pkce_s256_challenge,
    _oauth_default_redirect_uri,
    _oauth_redirect_uri_for_request,
    _normalized_base_url,
    _safe_url_log_origin,
    _market_api_log_origin,
    _safe_market_request_id,
    _market_auth_http_failure_category,
    _market_auth_network_failure_category,
    _auth_oauth_http_failure_category,
    _log_auth_oauth_failure,
    _market_download_http_failure_category,
    _auth_issuer,
    _write_private_json,
    _read_json_file,
    _oauth_token_snapshot_matches,
    _current_oauth_token_for_same_session_snapshot,
    _current_oauth_token_for_invalidated_snapshot,
    _oauth_status_after_cas_conflict,
    _write_oauth_token_if_matches,
    _commit_refreshed_oauth_token_sync,
    _unlink_oauth_token_if_matches,
    _unlink_oauth_token_if_unchanged,
    _start_oauth_session_sync,
    _commit_oauth_callback_sync,
    _read_oauth_complete_inputs_sync,
    _is_active_oauth_session_unlocked,
    _reject_active_oauth_session_sync,
    _commit_completed_oauth_session_sync,
    _logout_oauth_sync,
    _market_token_expires_soon,
    _market_token_is_expired,
    _oauth_state_revision,
    _oauth_subject_is_verified,
    _oauth_token_provenance_matches,
    _normalize_oauth_scopes,
    _fresh_cached_market_user,
    _extract_subject,
    _extract_auth_subject,
    _ensure_valid_oauth_token,
    _unlink_if_exists,
    _clear_oauth_session,
    _require_active_oauth_session,
    _exchange_oauth_code,
    _refresh_oauth_token,
    _revoke_oauth_token_best_effort,
    _unauthenticated_account_summary,
    _account_summary_for_invalidated_snapshot,
    _account_summary_cache_key,
    _fresh_account_summary,
    _store_account_summary,
    _store_account_summary_if_snapshot_matches_sync,
    _clear_account_summary_cache,
    _OAuthAccessTokenRejected,
    _MarketUserProbe,
    _market_oauth_state_message,
    _fetch_auth_userinfo,
    _fetch_current_market_user,
    _optional_text,
    _optional_nonnegative_int,
    _build_account_summary,
    _fetch_market_user,
    _log_invalid_market_user_response,
    _probe_market_user,
)
from ._market_bridge_install import (
    _market_numeric_plugin_id,
    _client_download_params,
    _post_market_download_count,
    _record_market_download_best_effort,
    _report_market_install_best_effort,
    _report_market_install,
    _bind_market_package_hash,
    _execute_install,
    _TaskError,
    _TaskCancelled,
    _finalize_task_success,
    _finalize_task_failure,
    _finalize_task_cancelled,
    _HUMAN_MESSAGES,
    _human_message_for,
    _set_task_stage,
    _raise_if_task_cancel_requested,
    _with_market_operation_status,
    _do_install,
    _replace_market_plugin_transaction,
    _find_active_user_entry,
    _market_entry_fingerprint,
    _do_upgrade,
    _build_market_override,
    _verify_sha256_file,
    _verify_sha256,
    _post_install_payload_check,
    _utc_iso_now,
    _DownloadAttemptError,
    _download_task_error,
    _retry_from_github_direct,
    _prepare_direct_github_fallback,
    _verify_downloaded_package_with_fallback,
    _wait_for_verification_task,
    _download_package_result,
    _download_package,
    _download_package_once,
    _format_bytes,
    _extract_filename,
)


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
    client_request_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    # Optional for older clients. A direct replacement can bind the version
    # shown to the user without entering the separate upgrade preview flow.
    expected_current_version: str | None = None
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


class MarketUpgradePreviewRequest(MarketInstallRequest):
    expected_current_version: str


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
    upgrade_preview: MarketUpgradePreview | None = None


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


# Expose facade schema types to sibling modules for runtime typing.get_type_hints() without circular imports.
_market_bridge_proxy_mod.MarketInstallRequest = MarketInstallRequest
_market_bridge_proxy_mod.MarketManualTakeoverConfirmationResponse = MarketManualTakeoverConfirmationResponse
_market_bridge_proxy_mod.MarketOverrideConfirmationResponse = MarketOverrideConfirmationResponse
_market_bridge_oauth_mod.MarketOAuthAccountSummaryResponse = MarketOAuthAccountSummaryResponse
_market_bridge_oauth_mod.MarketOAuthState = MarketOAuthState
_market_bridge_oauth_mod.MarketOAuthStatusResponse = MarketOAuthStatusResponse
_market_bridge_install_mod.MarketInstallRequest = MarketInstallRequest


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
async def market_download_preferences(
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    _verify_request_token(token, authorization)
    preferences, configured = await asyncio.to_thread(load_preferences)
    return {**dataclasses.asdict(preferences), "configured": configured}


@router.put("/download-preferences")
async def update_market_download_preferences(
    payload: MarketDownloadPreferences,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    _verify_request_token(token, authorization)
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
        pypi_source_id = payload.specified_pypi_source_id
        if payload.initialize_only and pypi_source_id is not None and await asyncio.to_thread(saved_pypi_choice):
            # A browser's copy seeds only a server without a PyPI choice of
            # its own: a damaged file can still hold a valid one, kept here.
            pypi_source_id = None
        if not (payload.initialize_only and configured):
            preferences = DownloadPreferences(
                mode=payload.mode, specified_source_id=payload.specified_source_id,
                specified_pypi_source_id=(
                    pypi_source_id or preferences.specified_pypi_source_id
                ),
            )
            await asyncio.to_thread(save_preferences, preferences)
    return {**dataclasses.asdict(preferences), "configured": True}


@router.post("/download-history/reset")
async def reset_market_download_history(
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, bool]:
    _verify_request_token(token, authorization)
    await reset_transfer_history()
    return {"ok": True}


@router.post(
    "/override-confirmation",
    response_model=MarketOverrideConfirmationResponse,
)
async def market_override_confirmation(
    payload: MarketInstallRequest,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> MarketOverrideConfirmationResponse:
    """Issue confirmation evidence before a builtin override is dispatched."""

    _verify_request_token(token, authorization)
    return await _build_market_override_confirmation(payload)


@router.post(
    "/takeover-confirmation",
    response_model=MarketManualTakeoverConfirmationResponse,
)
async def market_manual_takeover_confirmation(
    payload: MarketInstallRequest,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> MarketManualTakeoverConfirmationResponse:
    """Issue confirmation evidence before Market replaces a manual plugin."""

    _verify_request_token(token, authorization)
    return await _build_market_manual_takeover_confirmation(payload)


@router.post("/install", response_model=MarketInstallResponse)
async def market_install(
    payload: MarketInstallRequest,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
):
    """Trigger plugin installation from Market.

    Download package, validate SHA256, call install_package, then return task ID.
    Installation is asynchronous; frontends poll /market/tasks/{task_id}.

    v2 design section 3.4.2 selects install/upgrade/reinstall by mode.
    For upgrade/reinstall, the bridge coordinates stop, rename old directory, unpack,
    record, and start, reversing rollback steps on failure.
    """
    _verify_request_token(token, authorization)
    return await _queue_market_install(payload)


@router.post("/upgrade-preview", response_model=MarketInstallResponse)
async def market_upgrade_preview(
    payload: MarketUpgradePreviewRequest,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> MarketInstallResponse:
    """Prepare a single Market upgrade and wait for an explicit confirmation."""
    _verify_request_token(token, authorization)
    if payload.mode != "upgrade":
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_mode", "message": "An upgrade preview requires mode=upgrade"},
        )
    return await _queue_market_install(payload, preview=True)


def _existing_market_install(
    request_id: str | None, intent: tuple[object, ...], *, check_active: bool,
) -> MarketInstallResponse | None:
    for existing in _tasks.values():
        previous = existing.get("_install_intent")
        same_request = bool(request_id and existing.get("_client_request_id") == request_id)
        active = check_active and existing["status"] not in {"completed", "failed", "canceled"}
        if same_request or (active and previous and previous[0] == intent[0]):
            if previous == intent and (same_request or not request_id):
                return MarketInstallResponse(task_id=existing["task_id"], status=existing["status"])
            raise HTTPException(
                status_code=409,
                detail={"code": "market_install_conflict", "message": "Conflicting Market install request"},
            )
    return None


async def _queue_market_install(
    payload: MarketInstallRequest, *, preview: bool = False,
) -> MarketInstallResponse:
    request_error = _market_release_request_error(payload)
    if request_error is not None:
        raise HTTPException(
            status_code=400,
            detail={"code": "market_release_mismatch", "message": request_error},
        )
    # A completed replacement has already changed its own baseline. Recover
    # the accepted request before checking mutable state for a new install.
    expected_current_version = payload.expected_current_version
    intent = (
        str(payload.plugin_id).strip(), payload.version, payload.channel or "stable", payload.mode,
        payload.package_sha256, payload.payload_hash, payload.expected_plugin_toml_id,
        expected_current_version, preview,
    )
    _cleanup_tasks()
    if payload.client_request_id:
        accepted = _existing_market_install(payload.client_request_id, intent, check_active=False)
        if accepted is not None:
            return accepted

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
    base_fingerprint = None
    if payload.mode in ("upgrade", "reinstall"):
        mgr = get_install_source_manager()
        expected_plugin_id = payload.expected_plugin_toml_id or payload.plugin_id or ""
        entry = _find_active_user_entry(mgr, expected_plugin_id) if mgr is not None else None
        if expected_current_version is not None:
            recorded_version = getattr(getattr(entry, "source_detail", None), "version", None)
            if (
                getattr(entry, "channel", None) != "market"
                or recorded_version != expected_current_version
                or not expected_current_version.strip()
            ):
                raise HTTPException(
                    status_code=409,
                    detail={"code": "plugin_upgrade_plan_changed", "message": "The installed version changed"},
                )
            base_fingerprint = _market_entry_fingerprint(entry)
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

    # Another submission can win the slot during an awaited confirmation.
    # Recheck immediately before insertion, with no intervening await.
    existing = _existing_market_install(payload.client_request_id, intent, check_active=True)
    if existing is not None:
        return existing
    task_id = secrets.token_urlsafe(16)
    _tasks[task_id] = {
        "_client_request_id": payload.client_request_id,
        "_install_intent": intent,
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
    if base_fingerprint is not None:
        _tasks[task_id]["_upgrade_base_fingerprint"] = base_fingerprint
        _tasks[task_id]["_requires_upgrade_preview"] = preview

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


@router.get("/tasks/by-request/{request_id}", response_model=MarketInstallResponse)
async def market_task_by_request(
    request_id: Annotated[str, PathParam(pattern=r"^[a-f0-9]{32}$")],
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> MarketInstallResponse:
    """Recover an accepted submission without replaying the install or its confirmation."""
    _verify_request_token(token, authorization)
    _cleanup_tasks()
    for task in _tasks.values():
        if task.get("_client_request_id") == request_id:
            return MarketInstallResponse(task_id=task["task_id"], status=task["status"])
    raise HTTPException(status_code=404, detail="任务不存在")


@router.get("/tasks/{task_id}", response_model=MarketTaskStatus)
async def market_task_status(
    task_id: str,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
):
    """Query install-task progress."""
    _verify_request_token(token, authorization)
    _cleanup_tasks()

    task = _tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    return MarketTaskStatus(**task)


@router.post("/tasks/{task_id}/confirm-upgrade", response_model=MarketTaskStatus)
async def confirm_market_upgrade(
    task_id: str,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> MarketTaskStatus:
    """Approve the exact archive and installed snapshot held by the task."""
    _verify_request_token(token, authorization)
    _cleanup_tasks()
    task = _tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Upgrade task not found")
    confirmation = task.get("_upgrade_decision")
    if task.get("status") != "awaiting_confirmation" or confirmation is None or task.get("cancel_requested"):
        raise HTTPException(
            status_code=409,
            detail={"code": "plugin_upgrade_plan_changed", "message": "The upgrade preview is no longer pending"},
        )
    if asyncio.get_running_loop().time() >= task["_upgrade_deadline"]:
        raise HTTPException(
            status_code=409,
            detail={"code": "plugin_upgrade_preview_expired", "message": "The upgrade preview expired"},
        )
    _set_task_stage(
        task, status="verifying", stage="verify", progress=0.7, message="Checking the confirmed upgrade",
    )
    confirmation.set()
    return MarketTaskStatus(**task)


@router.post("/tasks/{task_id}/cancel", response_model=MarketTaskStatus)
async def cancel_market_install_task(
    task_id: str,
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
):
    """Request cancellation before the task begins writing plugin files.

    Downloading and verification cooperate with this flag. Once a task has
    entered a write stage — ``install`` for a fresh install, ``replace`` for the
    shared replacement transaction that owns stop/backup/deploy/restart —
    cancelling is rejected so no half-written plugin is left behind.
    """
    _verify_request_token(token, authorization)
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
    if confirmation := task.get("_upgrade_decision"):
        confirmation.set()
    return MarketTaskStatus(**task)


@router.get("/installed", response_model=MarketInstalledResponse)
async def market_installed(
    token: Annotated[str | None, Query(description="Bridge token")] = None,
    authorization: Annotated[str | None, Header()] = None,
):
    """List locally installed plugins.

    v2 design section 3.5 projects channel="market" lock entries as
    latest_install_source, exposing version/channel/sha256/payload_hash without
    extra requests for upgrade/yank decisions.
    """
    _verify_request_token(token, authorization)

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
        from plugin.server.application.plugins.code_catalog import (
            PluginCodeCatalog,
            is_symlink_or_reparse_point,
        )
        from plugin.server.infrastructure.host_state_store import HostStateStore

        path_policy = PluginCliPathPolicy.from_settings()
        host_store = getattr(mgr, "host_state_store", None) if mgr is not None else None
        catalog = PluginCodeCatalog(
            user_exec_root=path_policy.user_plugins_root,
            builtin_root=path_policy.builtin_plugins_root,
            host_state_store=host_store if isinstance(host_store, HostStateStore) else None,
        )
        seen_plugin_dirs: set[Path] = set()

        def _record_discovered_dir(root_kind: str, plugin_dir: Path) -> None:
            resolved_dir = plugin_dir.resolve(strict=False)
            if resolved_dir in seen_plugin_dirs:
                return
            manifest = resolved_dir / "plugin.toml"
            if (
                not manifest.is_file()
                or is_symlink_or_reparse_point(plugin_dir)
                or is_symlink_or_reparse_point(manifest)
            ):
                return
            seen_plugin_dirs.add(resolved_dir)
            manifest_plugin_id, version = _read_plugin_toml_metadata(manifest)
            plugin_id = manifest_plugin_id or resolved_dir.name
            entry: LockEntry | None = None
            if mgr is not None:
                try:
                    root_id, directory_name = classify_plugin_path(
                        resolved_dir,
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
                    and Path(pid_entry.directory_name).name == resolved_dir.name
                    and (
                        pid_entry.directory_name == resolved_dir.name
                        or (
                            root_kind == "user"
                            and (path_policy.user_plugins_root / pid_entry.directory_name).resolve(strict=False)
                            == resolved_dir
                        )
                    )
                ):
                    entry = pid_entry

            discovered.setdefault(plugin_id, {}).setdefault(root_kind, []).append(
                (resolved_dir, version, entry)
            )

        for root in _plugin_config_roots():
            if not root.is_dir():
                continue
            root_kind = "builtin" if root.resolve() == path_policy.builtin_plugins_root.resolve() else "user"
            if root_kind == "user":
                for item in catalog.list_active_user_plugin_dirs():
                    _record_discovered_dir("user", item.path)
            else:
                for manifest in sorted(root.glob("*/plugin.toml")):
                    plugin_dir = manifest.parent
                    if plugin_dir.name.startswith("."):
                        continue
                    _record_discovered_dir("builtin", plugin_dir)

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


def _verify_request_token(
    token: str | None,
    authorization: str | None,
) -> None:
    """Preserve single-arg _verify_token calls when no Authorization header is sent."""
    if authorization is not None:
        _verify_token(token, authorization=authorization)
    else:
        _verify_token(token)


_download_count_tasks: set[asyncio.Task[None]] = set()
