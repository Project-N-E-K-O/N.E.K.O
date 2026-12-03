"""Private theme-package install bridge for editor plugins.

A plugin compiles a semantic ``.neko-theme`` package (palette + material
preset + background images) and asks the host to install it. The control
channel's frame cap (~4 MiB) rules out shipping the bytes through the RPC
itself, so the request carries a *path* plus an optional SHA-256 digest
instead.

Trust model, in order:
  1. ``ctx.from_plugin`` is bound by the transport (``plugin/core/communication.py``
     stamps it from the authenticated connection) — a plugin cannot claim
     another identity.
  2. The path must resolve inside the requesting plugin's own data directory
     (resolved exactly the way the plugin SDK does), so one plugin can never
     make the host read another plugin's — or a user's — files. A symlink
     inside that directory pointing outside fails the same check, because
     containment is verified on the fully resolved path.
  3. The digest, when supplied, must match the bytes actually read.
  4. The bytes then travel to the Main import endpoint over loopback HTTP with
     the internal CSRF token. Main alone parses and validates the package
     (flat zip, size caps, palette schema, image limits) and owns storage,
     snapshots and compilation; this process never imports the theme store.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from plugin.core.rpc import RpcContext, RpcRemoteError
from plugin.sdk.shared.core.base_runtime import resolve_plugin_data_dir
from plugin.server.infrastructure.config_paths import _resolve_registered_plugin_config_path
from plugin.utils.http_imports import ensure_httpx

# NOTE: plugin.server.routes.knowledge_bridge / _market_bridge_proxy are
# imported inside the handler, not here. plugin.server.routes pulls the
# request router, whose handler registry imports this module while it is
# still initializing — a module-level routes import is a circular import.

#: Main's theme package import endpoint (multipart field "package").
_INSTALL_PATH = "/api/appearance/themes/import"
#: Mirrors the Main endpoint's package size cap.
_MAX_PACKAGE_BYTES = 32 * 1024 * 1024
#: Main decodes and stores the package; 30 s matches the RPC timeout the
#: plugin adapter uses, with a short connect phase (loopback or nothing).
_INSTALL_TIMEOUT = 30.0
_CONNECT_TIMEOUT = 2.0
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _plugin_data_roots(plugin_id: str) -> list[Path]:
    """Directories a plugin may reference theme packages from, most trusted first.

    The primary root is the SDK's own resolution (the same env / policy files
    the plugin process sees, so the paths agree by construction). The registry
    fallback covers an environment where the two processes resolved storage
    differently: the manifest directory is host-controlled and plugin-bound,
    so ``<manifest>/data`` is still that plugin's private tree.
    """
    roots: list[Path] = []
    try:
        roots.append(resolve_plugin_data_dir(SimpleNamespace(plugin_id=plugin_id)).resolve(strict=False))
    except Exception:  # pragma: no cover - resolver failure must not kill the bridge
        pass
    try:
        manifest = _resolve_registered_plugin_config_path(plugin_id)
    except TimeoutError:  # registry busy: the SDK root is still authoritative
        manifest = None
    if manifest is not None:
        roots.append((manifest.parent / "data").resolve(strict=False))
    return roots


def _resolve_package(raw: object, roots: list[Path]) -> Path:
    """Validate and resolve the requested package path, or raise ``RpcRemoteError``."""
    if not isinstance(raw, str) or not raw.strip():
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Missing theme package path"})
    text = raw.strip()
    candidates: list[Path] = []
    try:
        direct = Path(text)
    except (OSError, ValueError):
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Invalid theme package path"}) from None
    if direct.is_absolute():
        candidates.append(direct)
    else:
        # Relative paths anchor at the plugin's own data directories.
        candidates.extend(root / text for root in roots)
    if not candidates:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "No plugin data directory to resolve against"})
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not resolved.is_file() or resolved.suffix != ".neko-theme":
            continue
        if any(resolved == root or resolved.is_relative_to(root) for root in roots):
            return resolved
    raise RpcRemoteError({
        "code": "PERMISSION_DENIED",
        "message": "Theme package path is outside the requesting plugin's data directory",
    })


def _read_package(package: Path, expected_sha: object) -> tuple[bytes, str]:
    """Read and hash the package; verify the digest when one was supplied."""
    digest_expected = ""
    if isinstance(expected_sha, str) and expected_sha.strip():
        digest_expected = expected_sha.strip().lower()
        if _SHA256_RE.fullmatch(digest_expected) is None:
            raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Invalid package digest"})
    try:
        size = package.stat().st_size
    except OSError:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Theme package is not readable"}) from None
    if size <= 0 or size > _MAX_PACKAGE_BYTES:
        raise RpcRemoteError({"code": "PACKAGE_TOO_LARGE", "message": "Theme package exceeds its size limit"})
    try:
        payload = package.read_bytes()
    except OSError:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Theme package is not readable"}) from None
    digest = hashlib.sha256(payload).hexdigest()
    if digest_expected and digest != digest_expected:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Theme package digest mismatch"})
    return payload, digest


def _interpret_reply(status_code: int, body: Any) -> object:
    """Turn Main's import reply into the RPC result, or an ``RpcRemoteError``."""
    if status_code == 200 and isinstance(body, dict):
        if body.get("success") is False:
            reason = str(body.get("reason") or "rejected")
            raise RpcRemoteError({
                "code": reason,
                "message": str(body.get("message") or reason),
            })
        return body
    if isinstance(body, dict) and body.get("reason"):
        raise RpcRemoteError({
            "code": str(body["reason"]),
            "message": str(body.get("message") or body["reason"]),
        })
    raise RpcRemoteError({
        "code": "INTERNAL" if status_code >= 500 else "INVALID_ARGUMENT",
        "message": f"Unexpected import reply (HTTP {status_code})",
    })


async def handle_private_theme_install(ctx: RpcContext, request: dict[str, object]) -> object:
    """Install a theme package the requesting plugin compiled into its data dir."""
    plugin_id = str(getattr(ctx, "from_plugin", "") or "")
    if not plugin_id:
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Missing plugin identity"})
    if not isinstance(request, dict):
        raise RpcRemoteError({"code": "INVALID_ARGUMENT", "message": "Invalid install request"})

    roots = await asyncio.to_thread(_plugin_data_roots, plugin_id)
    package = _resolve_package(request.get("path"), roots)
    payload, _digest = await asyncio.to_thread(_read_package, package, request.get("sha256"))

    httpx = await ensure_httpx()
    # Lazy imports: utils.http.internal_client pulls httpx at module scope (the
    # deferred-import contract in plugin/tests forbids that at import time), and
    # both routes modules trigger plugin.server.routes -> request router ->
    # registry -> this module while it is still initializing.
    from plugin.server.routes._market_bridge_proxy import _main_server_port
    from plugin.server.routes.knowledge_bridge import main_write_headers
    from utils.http.internal_client import get_internal_http_client

    port = _main_server_port()
    client = get_internal_http_client()
    try:
        response = await client.post(
            f"http://127.0.0.1:{port}{_INSTALL_PATH}",
            headers=main_write_headers(port),
            files={"package": (package.name, payload, "application/octet-stream")},
            timeout=httpx.Timeout(_INSTALL_TIMEOUT, connect=_CONNECT_TIMEOUT),
        )
    except httpx.HTTPError:
        raise RpcRemoteError({
            "code": "HOST_UNAVAILABLE",
            "message": "Main theme import endpoint is unreachable",
        }) from None
    try:
        body = response.json()
    except ValueError:
        body = None
    return _interpret_reply(response.status_code, body)
