# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Loopback control client for the Electron desktop shell's fallback browser.

When no local Chrome/Edge/Brave/Chromium binary is installed, the Electron
desktop shell can launch an isolated Electron subprocess with a dedicated
``--user-data-dir`` and ``--remote-debugging-pipe``, bridging CDP over an
authenticated loopback WebSocket endpoint exposed via
``NEKO_ELECTRON_FALLBACK_BROWSER_URL`` and
``NEKO_ELECTRON_FALLBACK_BROWSER_TOKEN``.

Security invariants:
- Only loopback HTTP origins (``127.0.0.1``, ``localhost``, ``::1``) are
  accepted for the control URL, with no userinfo, query, or fragment.
- Returned CDP WebSocket URLs are also restricted to loopback ``ws://``
  endpoints and authenticated with the same Bearer token.
- All HTTP requests disable environment proxies (``trust_env=False``).
"""

from __future__ import annotations

import logging
import os
from urllib.parse import urlsplit

import httpx2 as httpx

logger = logging.getLogger(__name__)

URL_ENV = "NEKO_ELECTRON_FALLBACK_BROWSER_URL"
TOKEN_ENV = "NEKO_ELECTRON_FALLBACK_BROWSER_TOKEN"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ENSURE_TIMEOUT_SECONDS = 15.0
_CLOSE_TIMEOUT_SECONDS = 5.0
_KILL_SYNC_TIMEOUT_SECONDS = 1.5


def _validated_control_base() -> tuple[str, str] | None:
    """Return ``(base_url, token)`` if fallback browser env vars are validly configured, else None."""
    raw_url = (os.environ.get(URL_ENV) or "").strip()
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    if not raw_url or not token:
        return None
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "http"
        or parsed.hostname not in _LOOPBACK_HOSTS
        or port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        logger.warning("[BrowserFallback] Ignoring non-loopback or invalid %s", URL_ENV)
        return None
    path = parsed.path.rstrip("/")
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return f"http://{host}:{port}{path}", token


def _is_loopback_ws_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "ws"
        and parsed.hostname in _LOOPBACK_HOSTS
        and port is not None
        and parsed.username is None
        and parsed.password is None
    )


def fallback_configured() -> bool:
    """Return True when the Electron shell exposed a valid loopback fallback browser endpoint."""
    return _validated_control_base() is not None


def fallback_control_port() -> int | None:
    """Return the TCP port of the Electron fallback control server when configured, else None."""
    cfg = _validated_control_base()
    if cfg is None:
        return None
    return urlsplit(cfg[0]).port


def fallback_auth_headers() -> dict[str, str]:
    """Return Authorization headers for the authenticated fallback CDP WebSocket endpoint, or {}."""
    cfg = _validated_control_base()
    if cfg is None:
        return {}
    return {"Authorization": f"Bearer {cfg[1]}"}


async def ensure_fallback_endpoint() -> str | None:
    """Ask the Electron shell to ensure its isolated fallback browser is running and return its CDP ws URL."""
    cfg = _validated_control_base()
    if cfg is None:
        return None
    base, token = cfg
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_ENSURE_TIMEOUT_SECONDS, connect=2.0),
            proxy=None,
            trust_env=False,
        ) as client:
            resp = await client.post(
                f"{base}/fallback-browser/ensure",
                headers={"Authorization": f"Bearer {token}"},
                json={},
            )
        if not resp.is_success:
            logger.warning("[BrowserFallback] ensure failed with HTTP %s", resp.status_code)
            return None
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 - caller raises a clear NoBrowserError message
        logger.warning("[BrowserFallback] ensure request failed: %s", type(exc).__name__)
        return None
    endpoint = data.get("wsEndpoint") if isinstance(data, dict) else None
    if not isinstance(endpoint, str) or not _is_loopback_ws_url(endpoint.strip()):
        logger.warning("[BrowserFallback] ensure returned invalid wsEndpoint")
        return None
    return endpoint.strip()


async def close_fallback_browser() -> bool:
    """Ask the Electron shell to close its isolated fallback browser subprocess; never raises."""
    cfg = _validated_control_base()
    if cfg is None:
        return False
    base, token = cfg
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_CLOSE_TIMEOUT_SECONDS, connect=1.5),
            proxy=None,
            trust_env=False,
        ) as client:
            resp = await client.post(
                f"{base}/fallback-browser/close",
                headers={"Authorization": f"Bearer {token}"},
                json={},
            )
        return bool(resp.is_success)
    except Exception as exc:  # noqa: BLE001 - best-effort cleanup
        logger.debug("[BrowserFallback] close request failed: %s", type(exc).__name__)
        return False


def kill_fallback_browser_sync() -> None:
    """Best-effort synchronous close used from last-resort shutdown threads; never raises."""
    cfg = _validated_control_base()
    if cfg is None:
        return
    base, token = cfg
    try:
        with httpx.Client(
            timeout=httpx.Timeout(_KILL_SYNC_TIMEOUT_SECONDS, connect=0.8),
            proxy=None,
            trust_env=False,
        ) as client:
            client.post(
                f"{base}/fallback-browser/close",
                headers={"Authorization": f"Bearer {token}"},
                json={},
            )
    except Exception as exc:  # noqa: BLE001 - last-resort shutdown
        logger.debug("[BrowserFallback] sync close request failed: %s", type(exc).__name__)
