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

"""DashScope region URL normalization helpers."""

from __future__ import annotations

from contextlib import contextmanager
import socket
import threading
from urllib.parse import urlparse, urlunparse


# DashScope SDK api_key / base_websocket_api_url / base_http_api_url are module globals,
# written and read by cosyvoice TTS workers, /voice_preview, and voice_clone in one process.
# Concurrent flows (typically cloning while a TTS worker runs) can overwrite each other's
# globals between assignment and SDK construction/call, sending requests with another flow's
# key/region (Codex P1 #3258691457).
# All callers hold this lock across global writes + SDK construction + synchronous call.
# Once the SDK instance exists, its own internal state carries the request and the lock can be released.
DASHSCOPE_GLOBAL_LOCK = threading.Lock()
# dashscope.audio.tts_v2 uses websocket-client, which attempts DNS results
# serially. A black-holed IPv6 route can consume its fixed 5-second connection
# window before it reaches a working IPv4 address. Limit the workaround to the
# websocket-client module and DashScope hosts; HTTP and other providers stay
# untouched.
DASHSCOPE_WEBSOCKET_DNS_LOCK = threading.RLock()


DASHSCOPE_DOMESTIC_HOST = "dashscope.aliyuncs.com"
DASHSCOPE_INTL_HOSTS = frozenset({
    "dashscope-intl.aliyuncs.com",
    "dashscope-us.aliyuncs.com",
})
DASHSCOPE_ALLOWED_HOSTS = {
    DASHSCOPE_DOMESTIC_HOST,
    *DASHSCOPE_INTL_HOSTS,
}
DASHSCOPE_DEFAULT_HTTP_API_URL = "https://dashscope.aliyuncs.com/api/v1"


@contextmanager
def prefer_dashscope_websocket_ipv4():
    """Temporarily make websocket-client prefer IPv4 for DashScope hosts.

    websocket-client does not implement Happy Eyeballs. Keep IPv6 as a
    fallback when DNS has no IPv4 address, so IPv6-only networks still work.
    """
    import websocket._http as websocket_http

    original_socket_module = websocket_http.socket

    class _DashScopeSocketFacade:
        def getaddrinfo(self, host, *args, **kwargs):
            results = original_socket_module.getaddrinfo(host, *args, **kwargs)
            hostname = str(host or "").rstrip(".").lower()
            if hostname not in DASHSCOPE_ALLOWED_HOSTS:
                return results
            ipv4_results = [result for result in results if result[0] == socket.AF_INET]
            return ipv4_results or results

        def __getattr__(self, name):
            return getattr(original_socket_module, name)

    with DASHSCOPE_WEBSOCKET_DNS_LOCK:
        websocket_http.socket = _DashScopeSocketFacade()
        try:
            yield
        finally:
            websocket_http.socket = original_socket_module


def _dashscope_default_ws_url(path_tail: str) -> str:
    return urlunparse((
        "wss",
        "dashscope.aliyuncs.com",
        f"/api-ws/v1/{path_tail.strip('/')}",
        "",
        "",
        "",
    ))


def _extract_dashscope_scheme_and_host(base_url: str) -> tuple[str, str]:
    """Return ``(normalized_scheme, host)`` for a DashScope URL, or ``("", "")`` if rejected.

    Rejects userinfo, unsupported schemes, and non-default ports while allowing
    explicit standard ports (``:443`` for ``https``/``wss`` and ``:80`` for
    ``http``/``ws``) so URLs like ``https://dashscope.aliyuncs.com:443/...``
    normalize cleanly to the canonical DashScope host.
    """
    try:
        parsed = urlparse((base_url or "").strip())
        port = parsed.port
    except Exception:
        return "", ""
    if parsed.username is not None or parsed.password is not None:
        return "", ""
    host = (parsed.hostname or "").lower()
    if host not in DASHSCOPE_ALLOWED_HOSTS:
        return "", ""
    scheme = (parsed.scheme or "").lower()
    if scheme in ("https", "wss", ""):
        if port is not None and port != 443:
            return "", ""
        return "https", host
    if scheme in ("http", "ws"):
        if port is not None and port != 80:
            return "", ""
        return "http", host
    return "", ""


def dashscope_region_from_base(base_url: str, *, require_https: bool = False) -> str:
    """Return ``'domestic'`` or ``'intl'`` for a recognized DashScope URL, else ``''``.

    When ``require_https=True``, plaintext ``http://`` / ``ws://`` URLs return ``''``.
    """
    http_scheme, host = _extract_dashscope_scheme_and_host(base_url)
    if not host:
        return ""
    if require_https and http_scheme != "https":
        return ""
    if host == DASHSCOPE_DOMESTIC_HOST:
        return "domestic"
    if host in DASHSCOPE_INTL_HOSTS:
        return "intl"
    return ""


def dashscope_ws_url_from_base(base_url: str, path_tail: str, default_url: str = "") -> str:
    """Derive the corresponding WebSocket API address from a DashScope REST/WS address."""
    http_scheme, host = _extract_dashscope_scheme_and_host(base_url)
    if not host:
        return default_url
    ws_scheme = "wss" if http_scheme == "https" else "ws"
    return urlunparse((ws_scheme, host, f"/api-ws/v1/{path_tail.strip('/')}", "", "", ""))


def dashscope_http_url_from_base(base_url: str, default_url: str = "") -> str:
    """Derive the corresponding HTTP API address from a DashScope REST/WS address."""
    http_scheme, host = _extract_dashscope_scheme_and_host(base_url)
    if not host:
        return default_url
    return urlunparse((http_scheme, host, "/api/v1", "", "", ""))


def dashscope_compatible_url_from_base(
    base_url: str,
    default_url: str = "",
    *,
    require_https: bool = False,
) -> str:
    """Derive the canonical DashScope OpenAI-compatible REST URL from a DashScope URL."""
    http_scheme, host = _extract_dashscope_scheme_and_host(base_url)
    if not host:
        return default_url
    if require_https and http_scheme != "https":
        return default_url
    return urlunparse((http_scheme, host, "/compatible-mode/v1", "", "", ""))


def configure_dashscope_sdk_urls(
    dashscope_module,
    base_url: str,
    *,
    websocket_path: str = "inference",
    set_http: bool = True,
) -> None:
    """Make the DashScope SDK's HTTP / WebSocket addresses follow the current region."""
    ws_url = dashscope_ws_url_from_base(
        base_url,
        websocket_path,
        _dashscope_default_ws_url(websocket_path),
    )
    dashscope_module.base_websocket_api_url = ws_url
    if set_http:
        http_url = dashscope_http_url_from_base(base_url, DASHSCOPE_DEFAULT_HTTP_API_URL)
        dashscope_module.base_http_api_url = http_url
