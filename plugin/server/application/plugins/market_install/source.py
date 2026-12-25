"""Market install inputs, release provenance and installed-source identity."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from plugin.server.application.install_source import LockEntry

from .tasks import _TaskError

_ALLOWED_SUFFIXES = frozenset({".neko-plugin", ".neko-bundle"})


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
    # Bind a direct replacement to the installed version shown at confirmation.
    expected_current_version: str | None = None
    # v2 passes stable/beta channels to clients so lock entries retain complete evidence.
    channel: str | None = Field(
        default=None,
        description="Market 上 latest_version.channel；省略时按版本和摘要匹配发布记录",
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

    @field_validator("version")
    @classmethod
    def _normalize_version(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("package_sha256", mode="before")
    @classmethod
    def _validate_package_sha256(cls, value: object) -> str:
        return _normalize_required_sha256(str(value) if value is not None else None)

    @field_validator("on_conflict")
    @classmethod
    def _normalize_on_conflict(cls, value: str) -> str:
        del cls
        return "fail" if value == "rename" else value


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


class _MarketCatalogError(Exception):
    """Catalogue lookup failure; callers wrap it as HTTPException or _TaskError."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _market_release_request_error(payload: MarketInstallRequest) -> str | None:
    """Return why ``payload`` cannot be matched to a catalogue release, if at all."""

    if not str(payload.plugin_id or "").strip() or not str(payload.version or "").strip():
        return "Market 安装需要市场插件 ID 和版本"
    if ".." in payload.version or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", payload.version):
        return "Invalid Market version"
    channel = str(payload.channel or "").strip()
    if channel and channel not in ("stable", "beta"):
        return "Market 安装的发布通道只能是 stable 或 beta"
    return None


async def bind_market_package_hash(
    payload: MarketInstallRequest,
    *,
    fetch_release: Callable[[MarketInstallRequest], Awaitable[dict[str, Any]]],
) -> tuple[MarketInstallRequest, dict[str, Any]]:
    """Bind install bytes to a public, non-yanked Market release.

    Download URLs (including user-selected proxies) remain unchanged. The
    catalogue supplies the hash used to authorize the installed bytes and
    the release metadata recorded for them. This runs before download and
    before taking any plugin operation lock. Returns the bound payload and
    the catalogue row, which later task steps reuse instead of refetching.
    """
    try:
        release = await fetch_release(payload)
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


def _build_market_override(
    payload: MarketInstallRequest,
    *,
    mode: str,
    directory_name: str | None = None,
) -> dict[str, Any]:
    """Construct the ``install_source_override`` dict for upload_and_install.

    The CLI service checks the saved package against the Market digest
    before installing a replacement and records the digest it computes.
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


def _utc_iso_now() -> str:
    """Current UTC time in ISO 8601 with microsecond precision and ``Z`` suffix."""

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _extract_filename(url: str) -> str:
    """Extract filenames from URLs."""
    from urllib.parse import urlparse, unquote
    path = urlparse(url).path
    name = unquote(path.rsplit("/", 1)[-1]) if "/" in path else "package.neko-plugin"
    # Ensure a valid suffix.
    if not any(name.endswith(s) for s in _ALLOWED_SUFFIXES):
        name = name + ".neko-plugin"
    return name
