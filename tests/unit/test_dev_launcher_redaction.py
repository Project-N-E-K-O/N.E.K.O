from __future__ import annotations

import pytest

from scripts.dev_launcher.errors import Failure, build_failure, diagnostics_report, redact_url_credentials
from scripts.dev_launcher.logbus import LogBus


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "fatal: could not access 'https://mirror-user:encoded%40pass@mirror.example/neko.git?sig=secret'",
            "fatal: could not access 'https://[redacted]@mirror.example/neko.git?[redacted]'",
        ),
        (
            "（socks5h://proxy-user:proxy-pass@[::1]:1080） and ssh://token@mirror.example/repo",
            "（socks5h://[redacted]@[::1]:1080） and ssh://[redacted]@mirror.example/repo",
        ),
        (
            "Could not resolve proxy 'proxy-user:proxy-pass@proxy.example:8080'",
            "Could not resolve proxy '[redacted]@proxy.example:8080'",
        ),
        (
            "https://mirror.example/https://inner-user:inner-pass@github.example/repo#secret",
            "https://mirror.example/https://[redacted]@github.example/repo#[redacted]",
        ),
        (
            "https://mirror.example/org/repo@v2.git and maintainer@example.com",
            "https://mirror.example/org/repo@v2.git and maintainer@example.com",
        ),
    ],
)
def test_redaction_retains_safe_endpoint_details(source: str, expected: str) -> None:
    assert redact_url_credentials(source) == expected
    assert redact_url_credentials(expected) == expected


def test_token_only_bare_proxy_is_redacted_when_context_is_known() -> None:
    assert (
        redact_url_credentials("proxy-token@proxy.example:8080", bare_proxy=True)
        == "[redacted]@proxy.example:8080"
    )


def test_logbus_redacts_before_print_sink_and_buffer(capsys: pytest.CaptureFixture[str]) -> None:
    bus = LogBus()
    received: list[str] = []
    bus.set_sink(received.append)

    bus.write("镜像 https://mirror-user:mirror-pass@mirror.example/neko.git?token=mirror-token")

    assert len(received) == 1
    assert received[0].endswith("镜像 https://[redacted]@mirror.example/neko.git?[redacted]")
    assert bus.tail() == received
    assert bus.text() == received[0]
    assert capsys.readouterr().out == received[0] + "\n"


def test_build_failure_redacts_before_truncating_detail() -> None:
    failure = build_failure(
        "A" * 1950 + " https://" + "mirror-secret" * 50 + "@mirror.example/neko.git",
        log_tail=("http://proxy-user:proxy-secret@proxy.example:80",),
    )

    assert "mirror-secret" not in failure.detail
    assert "https://[redacted]@mirror.example/neko.git" in failure.detail
    assert failure.log_tail == ("http://[redacted]@proxy.example:80",)


def test_diagnostics_redacts_raw_failure_and_log_text() -> None:
    failure = Failure(
        "Startup failed",
        "Git timed out",
        "fetch https://mirror-credential@mirror.example/neko.git#mirror-token",
        exit_code=124,
    )
    report = diagnostics_report(
        failure=failure,
        repo=None,
        branch="main",
        head="abcdef",
        config_path=None,
        log_text="proxy-user:proxy-pass@proxy.example:8080",
    )

    assert "fetch https://[redacted]@mirror.example/neko.git#[redacted]" in failure.summary
    assert "fetch https://[redacted]@mirror.example/neko.git#[redacted]" in report
    assert "[redacted]@proxy.example:8080" in report
    assert "mirror-credential" not in report
    assert "mirror-token" not in report
    assert "proxy-pass" not in report
    assert "124" in report
