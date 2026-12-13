"""DashScope regional URL normalization regression tests."""

import socket
from types import SimpleNamespace

from utils.dashscope_region import (
    configure_dashscope_sdk_urls,
    dashscope_compatible_url_from_base,
    dashscope_http_url_from_base,
    dashscope_region_from_base,
    dashscope_ws_url_from_base,
    prefer_dashscope_websocket_ipv4,
)


def test_configure_dashscope_sdk_urls_resets_empty_base_to_default():
    """An empty base_url must not retain the previous international-region global state."""
    dashscope_module = SimpleNamespace(
        base_websocket_api_url="wss://dashscope-us.aliyuncs.com/api-ws/v1/inference",
        base_http_api_url="https://dashscope-us.aliyuncs.com/api/v1",
    )

    configure_dashscope_sdk_urls(dashscope_module, "", websocket_path="inference")

    assert dashscope_module.base_websocket_api_url == "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
    assert dashscope_module.base_http_api_url == "https://dashscope.aliyuncs.com/api/v1"


def test_dashscope_websocket_ipv4_preference_only_filters_dashscope_hosts(monkeypatch):
    """Broken IPv6 routes must not consume DashScope SDK's short WS timeout."""
    import websocket._http as websocket_http

    original_socket_module = websocket_http.socket
    ipv6_result = (socket.AF_INET6, socket.SOCK_STREAM, socket.SOL_TCP, "", ("2001:db8::1", 443, 0, 0))
    ipv4_result = (socket.AF_INET, socket.SOCK_STREAM, socket.SOL_TCP, "", ("192.0.2.1", 443))

    class FakeSocketModule:
        AF_INET = socket.AF_INET

        @staticmethod
        def getaddrinfo(host, *args, **kwargs):
            return [ipv6_result, ipv4_result]

        def __getattr__(self, name):
            return getattr(socket, name)

    monkeypatch.setattr(websocket_http, "socket", FakeSocketModule())
    try:
        with prefer_dashscope_websocket_ipv4():
            assert websocket_http.socket.getaddrinfo("dashscope.aliyuncs.com", 443) == [ipv4_result]
            assert websocket_http.socket.getaddrinfo("example.com", 443) == [ipv6_result, ipv4_result]
    finally:
        websocket_http.socket = original_socket_module


def test_dashscope_url_normalization_accepts_default_ports_and_rejects_nonstandard_or_spoofed():
    """Explicit standard ports (:443/:80) normalize cleanly; nonstandard ports and userinfo are rejected."""
    assert (
        dashscope_http_url_from_base("https://dashscope.aliyuncs.com:443/compatible-mode/v1")
        == "https://dashscope.aliyuncs.com/api/v1"
    )
    assert (
        dashscope_ws_url_from_base("https://dashscope.aliyuncs.com:443/compatible-mode/v1", "inference")
        == "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
    )
    assert (
        dashscope_http_url_from_base("wss://dashscope-intl.aliyuncs.com:443/api-ws/v1/inference")
        == "https://dashscope-intl.aliyuncs.com/api/v1"
    )
    assert (
        dashscope_http_url_from_base("http://dashscope.aliyuncs.com:80/api/v1")
        == "http://dashscope.aliyuncs.com/api/v1"
    )
    for rejected in (
        "https://dashscope.aliyuncs.com:8443/compatible-mode/v1",
        "https://dashscope.aliyuncs.com:80/compatible-mode/v1",
        "http://dashscope.aliyuncs.com:443/api/v1",
        "ftp://dashscope.aliyuncs.com/api/v1",
        "https://user:pass@dashscope.aliyuncs.com:443/api/v1",
        "https://dashscope.aliyuncs.com.evil.example:443/api/v1",
    ):
        assert dashscope_http_url_from_base(rejected) == "", rejected
        assert dashscope_ws_url_from_base(rejected, "inference") == "", rejected


def test_dashscope_region_from_base_classifies_domestic_intl_and_enforces_https():
    """dashscope_region_from_base distinguishes domestic/intl hosts and optionally requires HTTPS/WSS."""
    assert dashscope_region_from_base("https://dashscope.aliyuncs.com:443/compatible-mode/v1", require_https=True) == "domestic"
    assert dashscope_region_from_base("wss://dashscope.aliyuncs.com:443/api-ws/v1/inference", require_https=True) == "domestic"
    assert dashscope_region_from_base("https://dashscope-intl.aliyuncs.com:443/compatible-mode/v1", require_https=True) == "intl"
    assert dashscope_region_from_base("wss://dashscope-us.aliyuncs.com:443/api-ws/v1/inference", require_https=True) == "intl"
    assert dashscope_region_from_base("http://dashscope.aliyuncs.com/api/v1", require_https=False) == "domestic"
    assert dashscope_region_from_base("ws://dashscope.aliyuncs.com/api-ws/v1/inference", require_https=False) == "domestic"
    assert dashscope_region_from_base("http://dashscope-intl.aliyuncs.com/api/v1", require_https=False) == "intl"
    assert dashscope_region_from_base("ws://dashscope-us.aliyuncs.com/api-ws/v1/inference", require_https=False) == "intl"
    assert dashscope_region_from_base("http://dashscope.aliyuncs.com/api/v1", require_https=True) == ""
    assert dashscope_region_from_base("ws://dashscope.aliyuncs.com/api-ws/v1/inference", require_https=True) == ""
    assert dashscope_region_from_base("http://dashscope-intl.aliyuncs.com/api/v1", require_https=True) == ""
    assert dashscope_region_from_base("ws://dashscope-intl.aliyuncs.com/api-ws/v1/inference", require_https=True) == ""
    assert dashscope_region_from_base("https://dashscope-intl.aliyuncs.com:8443/v1", require_https=True) == ""
    assert dashscope_region_from_base("https://api.deepseek.com/v1", require_https=True) == ""


def test_dashscope_compatible_url_from_base_normalizes_intl_and_enforces_https():
    """dashscope_compatible_url_from_base maps verified DashScope HTTP/WS endpoints to canonical /compatible-mode/v1."""
    assert (
        dashscope_compatible_url_from_base("https://dashscope-us.aliyuncs.com/api/v1", require_https=True)
        == "https://dashscope-us.aliyuncs.com/compatible-mode/v1"
    )
    assert (
        dashscope_compatible_url_from_base("wss://dashscope-us.aliyuncs.com:443/api-ws/v1/inference", require_https=True)
        == "https://dashscope-us.aliyuncs.com/compatible-mode/v1"
    )
    assert (
        dashscope_compatible_url_from_base("https://dashscope-intl.aliyuncs.com/api/v1", require_https=True)
        == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    )
    assert (
        dashscope_compatible_url_from_base("http://dashscope-us.aliyuncs.com/api/v1", require_https=True)
        == ""
    )
    assert (
        dashscope_compatible_url_from_base("ws://dashscope-us.aliyuncs.com/api-ws/v1/inference", require_https=True)
        == ""
    )
    assert (
        dashscope_compatible_url_from_base("https://dashscope-us.aliyuncs.com.evil.example/api/v1", require_https=True)
        == ""
    )
