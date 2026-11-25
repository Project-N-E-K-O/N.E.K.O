"""Tests for utils.survey_client HTTPS / loopback enforcement."""
from __future__ import annotations

import json
import ssl
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from utils import survey_client, token_tracker


def test_survey_default_url_is_disabled():
    assert survey_client._SURVEY_SERVER_URL == ""
    assert survey_client.is_reporting_enabled() is False


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://118.31.122.91:8100",
        "http://example.com",
        "http://example.com:8100",
        "ftp://example.com",
        "https://",
    ],
)
def test_survey_rejects_plaintext_remote_and_invalid_urls(monkeypatch, bad_url):
    urlopen_called = False

    def _fail_urlopen(*_args, **_kwargs):
        nonlocal urlopen_called
        urlopen_called = True
        raise AssertionError("urlopen must not be called for rejected URL")

    monkeypatch.setattr(survey_client, "_SURVEY_SERVER_URL", bad_url)
    monkeypatch.setattr(token_tracker, "_DO_NOT_TRACK", False)
    monkeypatch.setattr(urllib.request, "urlopen", _fail_urlopen)

    assert survey_client._validate_survey_url(bad_url) == ""
    assert survey_client.is_reporting_enabled() is False
    assert survey_client.report_survey("v1", "submit", {"q1": "a"}) is False
    assert urlopen_called is False


def test_survey_https_passes_default_ssl_context(monkeypatch):
    seen: list[dict] = []

    class _FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def _fake_urlopen(req, **kwargs):
        seen.append({"url": req.full_url, "context": kwargs.get("context")})
        return _FakeResp()

    monkeypatch.setattr(survey_client, "_SURVEY_SERVER_URL", "https://survey.example.com/")
    monkeypatch.setattr(token_tracker, "_DO_NOT_TRACK", False)
    monkeypatch.setattr(token_tracker, "_get_anonymous_device_id", lambda: "dev-1234567890abcdef")
    monkeypatch.setattr(token_tracker, "_get_legacy_device_id", lambda: "")
    monkeypatch.setattr(token_tracker, "_get_app_version_from_changelog", lambda: "1.0.0")
    monkeypatch.setattr(token_tracker, "_get_telemetry_locale", lambda: "en")
    monkeypatch.setattr(token_tracker, "_get_telemetry_metadata", lambda: ("steam", "76561198000000001"))
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    assert survey_client.is_reporting_enabled() is True
    assert survey_client.report_survey("v1", "submit", {"q1": "yes"}) is True
    assert len(seen) == 1
    assert seen[0]["url"] == "https://survey.example.com/api/v1/survey"
    assert isinstance(seen[0]["context"], ssl.SSLContext)


def test_survey_allows_loopback_http_and_respects_do_not_track(monkeypatch):
    received: list[bytes] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received.append(self.rfile.read(length))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        monkeypatch.setattr(survey_client, "_SURVEY_SERVER_URL", url)
        monkeypatch.setattr(token_tracker, "_DO_NOT_TRACK", False)
        monkeypatch.setattr(token_tracker, "_get_anonymous_device_id", lambda: "dev-1234567890abcdef")
        monkeypatch.setattr(token_tracker, "_get_legacy_device_id", lambda: "")
        monkeypatch.setattr(token_tracker, "_get_app_version_from_changelog", lambda: "1.0.0")
        monkeypatch.setattr(token_tracker, "_get_telemetry_locale", lambda: "en")
        monkeypatch.setattr(token_tracker, "_get_telemetry_metadata", lambda: ("steam", "76561198000000001"))

        assert survey_client.report_survey("v1", "submit", {"q1": "ok"}) is True
        assert len(received) == 1
        body = json.loads(received[0].decode("utf-8"))
        assert body["payload"]["answers"] == {"q1": "ok"}

        monkeypatch.setattr(token_tracker, "_DO_NOT_TRACK", True)
        assert survey_client.is_reporting_enabled() is False
        assert survey_client.report_survey("v1", "submit", {"q1": "blocked"}) is False
        assert len(received) == 1
    finally:
        server.shutdown()
        server.server_close()
