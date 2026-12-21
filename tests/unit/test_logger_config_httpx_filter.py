import asyncio
import base64
import logging

import httpx2 as httpx
import pytest

from utils.logger_config import (
    HTTPX_SUPPRESSED_ON_SUCCESS_PATTERNS,
    RateLimitedEndpointFilter,
    create_httpx_filter,
    install_httpx_filter,
)

# Same format string httpx 0.28 uses in Client.send / AsyncClient.send.
_HTTPX_FORMAT = 'HTTP Request: %s %s "%s %d %s"'
_AVAILABILITY_URL = "http://127.0.0.1:48912/internal/knowledge/availability"
_LATEST_VERSIONS_URL = (
    "https://market.project-neko.cn/api/v1/plugins/latest-versions?ids=1,2"
)
_COMMUNITY = "https://community.project-neko.cn"
_VISIT_HUB_POLL_URLS = [
    f"{_COMMUNITY}/api/users/me",
    f"{_COMMUNITY}/api/users/me/presence",
    f"{_COMMUNITY}/api/users/299c447c-9c44-46d6-80c7-0aa140eb83c6/following?limit=100&offset=0",
    f"{_COMMUNITY}/api/notifications?unread=true&limit=100&offset=0",
]


def _httpx_record(url, status_code, reason="OK", level=logging.INFO, args=None):
    if args is None:
        args = ("GET", url, "HTTP/1.1", status_code, reason)
    return logging.LogRecord(
        name="httpx",
        level=level,
        pathname=__file__,
        lineno=1,
        msg=_HTTPX_FORMAT,
        args=args,
        exc_info=None,
    )


@pytest.mark.unit
@pytest.mark.parametrize("url", [_AVAILABILITY_URL, _LATEST_VERSIONS_URL])
@pytest.mark.parametrize("status_code", [200, 204, 299])
def test_success_only_patterns_hide_2xx(url, status_code):
    assert create_httpx_filter().filter(_httpx_record(url, status_code)) is False


@pytest.mark.unit
@pytest.mark.parametrize("url", [_AVAILABILITY_URL, _LATEST_VERSIONS_URL])
@pytest.mark.parametrize("status_code", [301, 404, 500, 503])
def test_success_only_patterns_keep_non_2xx(url, status_code):
    record = _httpx_record(url, status_code, reason="Error")
    assert create_httpx_filter().filter(record) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "args",
    [
        ("GET", _AVAILABILITY_URL, "HTTP/1.1", "200", "OK"),  # status not an int
        ("GET", _AVAILABILITY_URL, "HTTP/1.1", True, "OK"),  # bool is not a status
        ("GET", _AVAILABILITY_URL, "HTTP/1.1", 200),  # unexpected arity
    ],
)
def test_success_only_patterns_keep_records_without_readable_status(args):
    record = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="HTTP Request:" + " %s" * len(args),
        args=None,
        exc_info=None,
    )
    # Set args after construction: LogRecord unwraps a single mapping arg.
    record.args = args
    assert create_httpx_filter().filter(record) is True


@pytest.mark.unit
def test_success_only_patterns_keep_records_without_args():
    record = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=f"HTTP Request: GET {_AVAILABILITY_URL} 200 OK",
        args=None,
        exc_info=None,
    )
    assert create_httpx_filter().filter(record) is True


@pytest.mark.unit
@pytest.mark.parametrize("level", [logging.WARNING, logging.ERROR, logging.CRITICAL])
def test_warning_and_above_always_pass(level):
    record = _httpx_record(_AVAILABILITY_URL, 200, level=level)
    assert create_httpx_filter().filter(record) is True


@pytest.mark.unit
def test_unrelated_success_requests_are_kept():
    record = _httpx_record("http://127.0.0.1:48911/api/public-knowledge/status", 200)
    assert create_httpx_filter().filter(record) is True


@pytest.mark.unit
def test_full_suppression_still_ignores_status():
    # Existing patterns keep their status-agnostic semantics.
    record = _httpx_record("http://127.0.0.1:48915/mcp/availability", 500, reason="Error")
    assert create_httpx_filter().filter(record) is False


@pytest.mark.unit
def test_success_only_list_defaults_to_empty():
    flt = RateLimitedEndpointFilter(suppressed_endpoints=[])
    assert flt.suppressed_on_success_endpoints == []
    assert flt.filter(_httpx_record(_AVAILABILITY_URL, 200)) is True


@pytest.mark.unit
def test_success_only_patterns_cover_heartbeat_and_update_check():
    assert "/internal/knowledge/availability" in HTTPX_SUPPRESSED_ON_SUCCESS_PATTERNS
    assert "/api/v1/plugins/latest-versions" in HTTPX_SUPPRESSED_ON_SUCCESS_PATTERNS


@pytest.mark.unit
@pytest.mark.parametrize("url", _VISIT_HUB_POLL_URLS)
def test_visit_hub_poll_hidden_on_success_kept_on_failure(url):
    assert create_httpx_filter().filter(_httpx_record(url, 200)) is False
    assert create_httpx_filter().filter(_httpx_record(url, 401, reason="Unauthorized")) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "url",
    [
        f"{_COMMUNITY}/api/users/4c29341f-0ff5-4948-b74b-0be49cadc180/visit-invite",
        f"{_COMMUNITY}/api/notifications/eec52e10-603b-4b13-b72b-ae4c7c9c2cce/read",
        f"{_COMMUNITY}/api/visit/credentials",
    ],
)
def test_visit_actions_stay_visible(url):
    record = _httpx_record(url, 200, args=("POST", url, "HTTP/1.1", 200, "OK"))
    assert create_httpx_filter().filter(record) is True


@pytest.mark.unit
@pytest.mark.parametrize("logger_name", ["httpx2", "httpx"])
def test_install_httpx_filter_is_idempotent(monkeypatch, logger_name):
    httpx_logger = logging.getLogger(logger_name)
    monkeypatch.setattr(httpx_logger, "filters", [])
    # setattr (not delattr) so the marker is removed again on undo when absent.
    monkeypatch.setattr(httpx_logger, "_neko_httpx_filter_installed", False, raising=False)

    install_httpx_filter()
    install_httpx_filter()

    installed = [f for f in httpx_logger.filters if isinstance(f, RateLimitedEndpointFilter)]
    assert len(installed) == 1


class _MemoryLogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.mark.unit
def test_install_httpx_filter_redacts_real_httpx_credentials_and_preserves_query_suppression(
    monkeypatch,
    request,
):
    httpx_logger = logging.getLogger(httpx.__name__)
    monkeypatch.setattr(httpx_logger, "filters", [])
    monkeypatch.setattr(httpx_logger, "handlers", [])
    monkeypatch.setattr(httpx_logger, "propagate", False)
    # setLevel, not a plain attribute write: only setLevel clears the logging
    # module's isEnabledFor cache, which an earlier test may have filled at a
    # level that hides INFO.
    original_level = httpx_logger.level
    httpx_logger.setLevel(logging.INFO)
    request.addfinalizer(lambda: httpx_logger.setLevel(original_level))
    monkeypatch.setattr(httpx_logger, "_neko_httpx_filter_installed", False, raising=False)

    install_httpx_filter()
    sink = _MemoryLogHandler()
    httpx_logger.addHandler(sink)

    received_requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        received_requests.append(request)
        if "force_fail=1" in str(request.url.query, "utf-8"):
            return httpx.Response(401, text="unauthorized")
        return httpx.Response(200, json={"text": "ok"})

    async def _run():
        transport = httpx.MockTransport(_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            # 1) Custom ASR-style URL carrying both userinfo and query token.
            await client.post(
                "http://alice:pw-secret@lan-box:8081/v1/audio/transcriptions?token=TOPSECRET&lang=zh"
            )
            # 2) Query-matched success-only suppression patterns must still match before redaction.
            await client.get(
                f"{_COMMUNITY}/api/users/299c447c-9c44-46d6-80c7-0aa140eb83c6/following?limit=100&offset=0"
            )
            await client.get(
                f"{_COMMUNITY}/api/notifications?unread=true&limit=100&offset=0"
            )
            # 3) Non-2xx on a query-matched endpoint stays visible and is redacted.
            await client.get(
                f"{_COMMUNITY}/api/notifications?unread=true&token=FAILSEC&force_fail=1"
            )

    asyncio.run(_run())

    # Outbound authentication stays completely intact on the real request.
    asr_request = received_requests[0]
    expected_basic = "Basic " + base64.b64encode(b"alice:pw-secret").decode()
    assert asr_request.headers.get("Authorization") == expected_basic
    assert asr_request.url.query == b"token=TOPSECRET&lang=zh"

    # Exactly two log lines emitted (the two 2xx visit-hub polls were suppressed).
    assert len(sink.messages) == 2
    logged = sink.messages[0]
    assert "http://***@lan-box:8081/v1/audio/transcriptions?token=***&lang=***" in logged
    assert "alice" not in logged
    assert "pw-secret" not in logged
    assert "TOPSECRET" not in logged
    assert "=zh" not in logged

    failed_logged = sink.messages[1]
    assert f"{_COMMUNITY}/api/notifications?unread=***&token=***&force_fail=***" in failed_logged
    assert "FAILSEC" not in failed_logged


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_url", "expected_url", "forbidden"),
    [
        (
            "http://user:p@ss@lan-box:8081/v1?api_key=SECRET",
            "http://***@lan-box:8081/v1?api_key=***",
            ("user", "p@ss", "SECRET"),
        ),
        (
            "http://sk-user-only@[::1]:8081/v1/audio/transcriptions?SECRET_BARE#frag-secret",
            "http://***@[::1]:8081/v1/audio/transcriptions?***#***",
            ("sk-user-only", "SECRET_BARE", "frag-secret"),
        ),
        (
            "https://plain.example/v1/models",
            "https://plain.example/v1/models",
            (),
        ),
    ],
)
def test_httpx_filter_redacts_url_edge_cases(raw_url, expected_url, forbidden):
    flt = create_httpx_filter()
    record = _httpx_record(raw_url, 200)
    assert flt.filter(record) is True
    rendered = record.getMessage()
    assert expected_url in rendered
    for secret in forbidden:
        assert secret not in rendered


@pytest.mark.unit
def test_httpx_filter_redacts_warning_and_rate_limited_and_preformatted_records():
    flt = create_httpx_filter()

    warning_record = _httpx_record(
        "http://u:pw@host/v1?token=SEC1", 500, reason="Err", level=logging.WARNING
    )
    assert flt.filter(warning_record) is True
    assert "pw" not in warning_record.getMessage()
    assert "SEC1" not in warning_record.getMessage()
    assert "http://***@host/v1?token=***" in warning_record.getMessage()

    rate_limited = _httpx_record("http://u:pw@host/tasks?token=SEC2", 200)
    assert flt.filter(rate_limited) is True
    assert "pw" not in rate_limited.getMessage()
    assert "SEC2" not in rate_limited.getMessage()
    assert "http://***@host/tasks?token=***" in rate_limited.getMessage()

    preformatted = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='HTTP Request: POST http://u:pw@host/v1?token=SEC3 "HTTP/1.1 200 OK"',
        args=None,
        exc_info=None,
    )
    assert flt.filter(preformatted) is True
    assert "pw" not in preformatted.getMessage()
    assert "SEC3" not in preformatted.getMessage()
    assert "http://***@host/v1?token=***" in preformatted.getMessage()


@pytest.mark.unit
def test_httpx_filter_redacts_preformatted_record_with_single_quote_in_path():
    flt = create_httpx_filter()
    preformatted = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="HTTP Request: GET https://host/o'hare?token=SEC4 \"HTTP/1.1 200 OK\"",
        args=None,
        exc_info=None,
    )
    assert flt.filter(preformatted) is True
    rendered = preformatted.getMessage()
    assert "SEC4" not in rendered
    assert "https://host/o'hare?token=***" in rendered
    assert rendered.endswith('"HTTP/1.1 200 OK"')


# ---------------------------------------------------------------------------
# Merged from test_service_httpx_filter_install.py
# ---------------------------------------------------------------------------

# Agent and Memory install the httpx log filter in their own processes.

import importlib
import logging
import sys

import pytest

import utils.logger_config as logger_config
from utils.logger_config import RateLimitedEndpointFilter


@pytest.mark.unit
@pytest.mark.parametrize("module_name", ["app.agent_server._shared", "app.memory_server._shared"])
@pytest.mark.parametrize("logger_name", ["httpx2", "httpx"])
def test_service_logging_setup_installs_httpx_filter(monkeypatch, module_name, logger_name):
    # Agent and Memory run in their own processes, so their logging setup must
    # attach the filter itself instead of relying on Main having done it.
    httpx_logger = logging.getLogger(logger_name)
    monkeypatch.setattr(httpx_logger, "filters", [])
    monkeypatch.setattr(httpx_logger, "_neko_httpx_filter_installed", False, raising=False)

    # Re-run the module body, then put the original module back (in sys.modules
    # and on the parent package) so other tests keep the shared state they use.
    package_name, _, attr = module_name.rpartition(".")
    package = importlib.import_module(package_name)
    original = importlib.import_module(module_name)
    monkeypatch.setattr(package, attr, original)
    # The re-run must not set logging up again: that would close and replace the
    # service's handlers and write the start banner to the user's log directory.
    monkeypatch.setattr(
        logger_config, "setup_logging", lambda *args, **kwargs: (original.logger, original.log_config)
    )
    monkeypatch.delitem(sys.modules, module_name)
    importlib.import_module(module_name)

    installed = [f for f in httpx_logger.filters if isinstance(f, RateLimitedEndpointFilter)]
    assert len(installed) == 1
