import json
import os

import httpx
from fastapi import FastAPI, Request

import config as cfg
from plugin.server import market_protocol_handler
from plugin.server.infrastructure import package_download
from utils.instance_access import INTERNAL_SERVICE_HEADER, InstanceAccessMiddleware


def test_protocol_install_poll_timeout_covers_a_stalled_download_read() -> None:
    assert market_protocol_handler._INSTALL_POLL_TIMEOUT_SECONDS > package_download.REQUEST_TIMEOUT


def test_protocol_install_requires_market_id_and_version(monkeypatch) -> None:
    notices: list[str] = []

    async def forbidden(**kwargs):
        raise AssertionError("install without a catalogue identity reached the bridge")

    monkeypatch.setattr(market_protocol_handler, "_call_local_install", forbidden)
    monkeypatch.setattr(
        market_protocol_handler,
        "_show_notification",
        lambda message, title: notices.append(message),
    )
    base = {"url": "https://example.test/p.neko-plugin", "sha256": "a" * 64}
    for params in (base, {**base, "id": "42"}, {**base, "version": "1.0.0"}):
        assert market_protocol_handler._handle_install(params) == 1
    assert len(notices) == 3


def _clear_proxy_env(monkeypatch) -> None:
    """Ensure monkeypatch restores proxy/remote/instance env vars even when originally unset."""
    for env_name in (
        "NEKO_BEHIND_PROXY",
        "NEKO_ACTIVITY_TRACKER_REMOTE",
        "ACTIVITY_TRACKER_REMOTE",
        "NEKO_INSTANCE_ACCESS_KEY",
    ):
        monkeypatch.setenv(env_name, "")
        monkeypatch.delenv(env_name)


def test_protocol_handler_main_loads_project_dotenv_and_signs_market_install(tmp_path, monkeypatch) -> None:
    """Standalone `main()` loads project `.env` with `override=False` so proxy/remote flags sign `/market/install`."""
    dotenv_key = "protocol-dotenv-instance-key-" + "x" * 40
    _clear_proxy_env(monkeypatch)

    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(
        f"NEKO_BEHIND_PROXY=1\nNEKO_INSTANCE_ACCESS_KEY={dotenv_key}\n",
        encoding="utf-8",
    )
    main_port = int(cfg.MAIN_SERVER_PORT)
    bridge_path = tmp_path / "bridge.json"
    bridge_path.write_text(
        json.dumps({"token": "bridge-tok", "port": main_port}),
        encoding="utf-8",
    )

    monkeypatch.setattr(market_protocol_handler, "_project_dotenv_path", lambda: dotenv_path)
    monkeypatch.setattr(market_protocol_handler, "_BRIDGE_FILE", bridge_path)
    monkeypatch.setattr(market_protocol_handler, "_INSTALL_POLL_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(market_protocol_handler, "_confirm_install", lambda **_kw: True)
    monkeypatch.setattr(market_protocol_handler, "_show_notification", lambda *_args: None)

    captured: list[tuple[str, dict[str, str], object]] = []
    app = FastAPI()

    @app.post("/market/install")
    async def market_install(request: Request):
        captured.append((
            request.url.path,
            {k.lower(): v for k, v in request.headers.items()},
            request.scope.get("neko.instance_identity"),
        ))
        return {"success": True, "task_id": "t1"}

    @app.get("/market/tasks/{task_id}")
    async def market_task_status(request: Request, task_id: str):
        captured.append((
            request.url.path,
            {k.lower(): v for k, v in request.headers.items()},
            request.scope.get("neko.instance_identity"),
        ))
        return {"status": "completed", "plugin_id": "demo", "task_id": task_id}

    app.add_middleware(InstanceAccessMiddleware)

    real_client = httpx.AsyncClient

    def transport_client(*_args, **kwargs):
        return real_client(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            **kwargs,
        )

    monkeypatch.setattr(httpx, "AsyncClient", transport_client)

    uri = f"neko://install?url=https://example.test/p.neko-plugin&sha256={'a' * 64}&id=demo&version=1.0.0"
    rc = market_protocol_handler.main([uri])

    assert rc == 0
    assert len(captured) == 2
    install_path, install_headers, install_identity = captured[0]
    assert install_path == "/market/install"
    assert INTERNAL_SERVICE_HEADER in install_headers
    assert install_identity == "internal"
    assert captured[1][0] == "/market/tasks/t1"
    assert INTERNAL_SERVICE_HEADER in captured[1][1]
    assert captured[1][2] == "internal"

    # Explicit process environment takes precedence over .env (override=False).
    captured.clear()
    monkeypatch.setenv("NEKO_BEHIND_PROXY", "0")
    rc_override = market_protocol_handler.main([uri])

    assert rc_override == 0
    assert os.environ["NEKO_BEHIND_PROXY"] == "0"
    assert len(captured) == 2
    assert INTERNAL_SERVICE_HEADER not in captured[0][1]
    assert captured[0][2] is None


async def test_protocol_handler_signs_live_bridge_fallback_port_without_broadening_default_hooks(
    tmp_path, monkeypatch
) -> None:
    """Fallback Main port from bridge.json is signed per-client only; default hooks still reject that port."""
    from utils.instance_access import _verified
    from utils.internal_http_client import internal_service_event_hooks

    dotenv_key = "protocol-bridge-fallback-key-" + "y" * 40
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("NEKO_USER_PLUGIN_SERVER_PORT", "")
    monkeypatch.delenv("NEKO_USER_PLUGIN_SERVER_PORT")

    monkeypatch.setattr(cfg, "MAIN_SERVER_PORT", 48911)
    monkeypatch.setattr(cfg, "MEMORY_SERVER_PORT", 48912)
    monkeypatch.setattr(cfg, "TOOL_SERVER_PORT", 48915)
    monkeypatch.setattr(cfg, "USER_PLUGIN_SERVER_PORT", 48916)
    monkeypatch.setattr(cfg, "USER_PLUGIN_BASE", "http://127.0.0.1:48916")

    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(
        f"NEKO_BEHIND_PROXY=1\nNEKO_INSTANCE_ACCESS_KEY={dotenv_key}\n",
        encoding="utf-8",
    )
    fallback_port = 48919
    bridge_path = tmp_path / "bridge.json"
    bridge_path.write_text(
        json.dumps({"token": "bridge-tok", "port": fallback_port}),
        encoding="utf-8",
    )

    monkeypatch.setattr(market_protocol_handler, "_project_dotenv_path", lambda: dotenv_path)
    monkeypatch.setattr(market_protocol_handler, "_BRIDGE_FILE", bridge_path)
    monkeypatch.setattr(market_protocol_handler, "_INSTALL_POLL_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(market_protocol_handler, "_confirm_install", lambda **_kw: True)
    monkeypatch.setattr(market_protocol_handler, "_show_notification", lambda *_args: None)

    captured: list[tuple[str, dict[str, str], object]] = []
    app = FastAPI()

    @app.post("/market/install")
    async def market_install(request: Request):
        captured.append((
            request.url.path,
            {k.lower(): v for k, v in request.headers.items()},
            request.scope.get("neko.instance_identity"),
        ))
        return {"success": True, "task_id": "t-fb"}

    @app.get("/market/tasks/{task_id}")
    async def market_task_status(request: Request, task_id: str):
        captured.append((
            request.url.path,
            {k.lower(): v for k, v in request.headers.items()},
            request.scope.get("neko.instance_identity"),
        ))
        return {"status": "completed", "plugin_id": "demo", "task_id": task_id}

    app.add_middleware(InstanceAccessMiddleware)

    real_client = httpx.AsyncClient

    def transport_client(*_args, **kwargs):
        return real_client(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            **kwargs,
        )

    monkeypatch.setattr(httpx, "AsyncClient", transport_client)

    rc = await market_protocol_handler._call_local_install(
        package_url="https://example.test/p.neko-plugin",
        package_sha256="b" * 64,
        plugin_id="demo",
        version="1.0.0",
        payload_hash=None,
        channel=None,
        published_at=None,
        expected_plugin_toml_id=None,
        mode="install",
        on_conflict="fail",
    )

    assert rc == 0
    assert len(captured) == 2
    install_proof = captured[0][1][INTERNAL_SERVICE_HEADER]
    assert captured[0][2] == "internal"
    assert _verified(dotenv_key, "internal-service", f"POST:{fallback_port}:/market/install", install_proof) == "internal"
    assert _verified(dotenv_key, "internal-service", "POST:48911:/market/install", install_proof) is None
    poll_proof = captured[1][1][INTERNAL_SERVICE_HEADER]
    assert captured[1][2] == "internal"
    assert _verified(dotenv_key, "internal-service", f"GET:{fallback_port}:/market/tasks/t-fb", poll_proof) == "internal"

    # Negative control: a separate client using default hooks does not sign fallback_port.
    captured.clear()
    async with real_client(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
        event_hooks=internal_service_event_hooks(),
    ) as unprivileged_client:
        denied = await unprivileged_client.post(f"http://127.0.0.1:{fallback_port}/market/install", params={"token": "bridge-tok"})
    assert denied.status_code == 401
    assert denied.json()["detail"] == "instance_authorization_required"
    assert captured == []


def test_protocol_handler_malformed_dotenv_allows_open_but_fails_closed_for_install(
    tmp_path, monkeypatch
) -> None:
    """Malformed non-UTF-8 .env must not break neko://open, and must abort neko://install fail-closed without HTTP."""
    _clear_proxy_env(monkeypatch)
    bad_dotenv = tmp_path / ".env"
    bad_dotenv.write_bytes(b"\xff\xfe\x00invalid-utf8")

    bridge_path = tmp_path / "bridge.json"
    bridge_path.write_text(
        json.dumps({"token": "bridge-tok", "port": int(cfg.MAIN_SERVER_PORT)}),
        encoding="utf-8",
    )

    notices: list[str] = []
    monkeypatch.setattr(market_protocol_handler, "_project_dotenv_path", lambda: bad_dotenv)
    monkeypatch.setattr(market_protocol_handler, "_BRIDGE_FILE", bridge_path)
    monkeypatch.setattr(market_protocol_handler, "_confirm_install", lambda **_kw: True)
    monkeypatch.setattr(market_protocol_handler, "_show_notification", lambda msg, _title: notices.append(msg))

    assert market_protocol_handler.main(["neko://open?plugin=demo"]) == 0

    http_client_calls = 0

    def forbid_http(*_args, **_kwargs):
        nonlocal http_client_calls
        http_client_calls += 1
        raise AssertionError("HTTP must not be attempted when .env cannot be read")

    monkeypatch.setattr(httpx, "AsyncClient", forbid_http)
    install_uri = f"neko://install?url=https://example.test/p.neko-plugin&sha256={'c' * 64}&id=demo&version=1.0.0"
    assert market_protocol_handler.main([install_uri]) == 1
    assert http_client_calls == 0
    assert any(".env" in msg for msg in notices)


def test_protocol_install_requires_user_confirmation(monkeypatch) -> None:
    called: list[dict[str, object]] = []

    async def fake_install(**kwargs):
        called.append(kwargs)
        return 0

    monkeypatch.setattr(market_protocol_handler, "_call_local_install", fake_install)
    params = {
        "url": "https://example.test/p.neko-plugin",
        "sha256": "a" * 64,
        "id": "demo",
        "version": "1.0.0",
    }

    monkeypatch.setattr(market_protocol_handler, "_confirm_install", lambda **_kw: False)
    assert market_protocol_handler._handle_install(params) == 1
    assert called == []

    monkeypatch.setattr(market_protocol_handler, "_confirm_install", lambda **_kw: True)
    assert market_protocol_handler._handle_install(params) == 0
    assert len(called) == 1
    assert called[0]["plugin_id"] == "demo"


def test_protocol_install_rejects_malformed_params_and_non_http_urls(monkeypatch) -> None:
    async def forbidden(**kwargs):
        raise AssertionError("invalid URI reached _call_local_install")

    monkeypatch.setattr(market_protocol_handler, "_call_local_install", forbidden)
    monkeypatch.setattr(market_protocol_handler, "_show_notification", lambda *_args: None)
    monkeypatch.setattr(
        market_protocol_handler,
        "_confirm_install",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("invalid URI reached confirmation")),
    )

    # Repeated query params rejected at handle_uri.
    assert (
        market_protocol_handler.handle_uri(
            "neko://install?url=https://a.test/p&url=https://b.test/p&sha256="
            + "a" * 64
            + "&id=demo&version=1.0.0"
        )
        == 1
    )
    # Non-http(s) URL scheme rejected.
    assert (
        market_protocol_handler.handle_uri(
            "neko://install?url=file:///tmp/evil.neko-plugin&sha256="
            + "a" * 64
            + "&id=demo&version=1.0.0"
        )
        == 1
    )
    # Malformed sha256 rejected.
    assert (
        market_protocol_handler.handle_uri(
            "neko://install?url=https://example.test/p&sha256=not-hex&id=demo&version=1.0.0"
        )
        == 1
    )


def test_confirm_install_fails_closed_on_headless_error_or_timeout(monkeypatch) -> None:
    import platform
    import subprocess
    import sys

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("osascript", 60)),
    )
    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo",
            version="1.0.0",
            package_url="https://example.test/p.neko-plugin",
        )
        is False
    )

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(sys, "stdin", type("_FakeStdin", (), {"isatty": staticmethod(lambda: False)})())
    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo",
            version="1.0.0",
            package_url="https://example.test/p.neko-plugin",
        )
        is False
    )


def test_protocol_handler_fails_closed_on_malformed_ipv6_and_invalid_port_urls(monkeypatch) -> None:
    async def forbidden(**kwargs):
        raise AssertionError("malformed URI reached _call_local_install")

    monkeypatch.setattr(market_protocol_handler, "_call_local_install", forbidden)
    monkeypatch.setattr(market_protocol_handler, "_show_notification", lambda *_args: None)
    monkeypatch.setattr(
        market_protocol_handler,
        "_confirm_install",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("malformed URI reached confirmation")),
    )

    assert market_protocol_handler.handle_uri("neko://[bad") == 1
    for bad_url in (
        "https://[bad/p.neko-plugin",
        "https://example.test:99999/p.neko-plugin",
        "https://example.test:abc/p.neko-plugin",
    ):
        assert (
            market_protocol_handler.handle_uri(
                f"neko://install?url={bad_url}&sha256={'a' * 64}&id=demo&version=1.0.0"
            )
            == 1
        )


def test_confirm_install_fails_closed_on_malformed_url_and_log_redacts_userinfo() -> None:
    from urllib.parse import urlparse

    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo",
            version="1.0.0",
            package_url="https://[bad/p.neko-plugin",
        )
        is False
    )
    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo",
            version="1.0.0",
            package_url="https://example.test:99999/p.neko-plugin",
        )
        is False
    )

    redacted = market_protocol_handler._safe_uri_for_log(
        urlparse(
            "neko://install?url=https://user:secret@example.test/p.neko-plugin&token=tok-secret-val"
        )
    )
    assert "secret" not in redacted
    assert "user" not in redacted
    assert "tok-secret-val" not in redacted


def test_protocol_install_rejects_empty_hostname_authority_urls(monkeypatch) -> None:
    async def forbidden(**kwargs):
        raise AssertionError("empty-hostname URI reached _call_local_install")

    monkeypatch.setattr(market_protocol_handler, "_call_local_install", forbidden)
    monkeypatch.setattr(market_protocol_handler, "_show_notification", lambda *_args: None)
    monkeypatch.setattr(
        market_protocol_handler,
        "_confirm_install",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("empty-hostname URI reached confirmation")),
    )

    from urllib.parse import quote

    for bad_url in (
        "https://user@/pkg.neko-plugin",
        "https://user:secret@/pkg.neko-plugin",
        "https://:8080/pkg.neko-plugin",
    ):
        uri = (
            f"neko://install?url={quote(bad_url, safe='')}"
            f"&sha256={'a' * 64}&id=demo&version=1.0.0"
        )
        assert market_protocol_handler.handle_uri(uri) == 1


def test_confirm_install_fails_closed_on_empty_netloc_or_missing_hostname_without_raw_url_leak(
    monkeypatch,
) -> None:
    import platform
    import subprocess

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("dialog must not run on invalid URL")),
    )

    from types import SimpleNamespace

    captured_warnings: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(
        market_protocol_handler,
        "logger",
        SimpleNamespace(warning=lambda msg, *args: captured_warnings.append((msg, args))),
    )

    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo",
            version="1.0.0",
            package_url="file:///tmp/evil.neko-plugin?token=leak123",
        )
        is False
    )
    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo",
            version="1.0.0",
            package_url="https://user:leak456@/pkg.neko-plugin",
        )
        is False
    )
    logged_text = " ".join(str(arg) for _, args in captured_warnings for arg in args)
    assert "leak123" not in logged_text
    assert "leak456" not in logged_text


def test_safe_uri_for_log_redacts_case_insensitive_sensitive_keys_and_nested_url() -> None:
    from urllib.parse import urlparse

    redacted = market_protocol_handler._safe_uri_for_log(
        urlparse(
            "neko://install?URL=https://u:pw@ex.test/p?TOKEN=t1&Signature=s1&Code=c1"
        )
    )
    for leaked in ("pw", "u@", "t1", "s1", "c1"):
        assert leaked not in redacted


def test_safe_uri_for_log_and_handle_uri_redact_double_nested_url_credentials(monkeypatch) -> None:
    from types import SimpleNamespace
    from urllib.parse import quote, urlparse

    double_nested = (
        "neko://install?url="
        + quote("https://a.test/redir?url=" + quote("https://u:deep_pw@b.test/y?token=deep_tok", safe=""), safe="")
        + f"&sha256={'a' * 64}&id=demo&version=1.0.0"
    )
    redacted = market_protocol_handler._safe_uri_for_log(urlparse(double_nested))
    assert "deep_pw" not in redacted
    assert "deep_tok" not in redacted

    logged_infos: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(
        market_protocol_handler,
        "logger",
        SimpleNamespace(
            info=lambda msg, *args: logged_infos.append((msg, args)),
            warning=lambda *_a, **_kw: None,
            error=lambda *_a, **_kw: None,
        ),
    )
    monkeypatch.setattr(market_protocol_handler, "_confirm_install", lambda **_kw: False)
    assert market_protocol_handler.handle_uri(double_nested) == 1
    logged = " ".join(str(arg) for _, args in logged_infos for arg in args)
    assert "deep_pw" not in logged
    assert "deep_tok" not in logged


def test_malformed_nfkc_url_error_logs_never_leak_userinfo_password(monkeypatch) -> None:
    from types import SimpleNamespace
    from urllib.parse import quote

    captured: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(
        market_protocol_handler,
        "logger",
        SimpleNamespace(
            info=lambda msg, *args: captured.append((msg, args)),
            warning=lambda msg, *args: captured.append((msg, args)),
            error=lambda msg, *args: captured.append((msg, args)),
        ),
    )
    monkeypatch.setattr(market_protocol_handler, "_show_notification", lambda *_args: None)

    nfkc_bad_url = "https://user:NFKC_SECRET_PW@example.test\uff0fpkg.neko-plugin"
    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo",
            version="1.0.0",
            package_url=nfkc_bad_url,
        )
        is False
    )
    assert (
        market_protocol_handler.handle_uri(
            f"neko://install?url={quote(nfkc_bad_url, safe='')}&sha256={'a' * 64}&id=demo&version=1.0.0"
        )
        == 1
    )
    assert market_protocol_handler.handle_uri(f"neko://user:NFKC_SECRET_PW@example.test\uff0fpkg") == 1

    logged = " ".join(str(arg) for _, args in captured for arg in args)
    assert "NFKC_SECRET_PW" not in logged


def test_confirm_install_linux_zenity_uses_no_markup_and_displays_mode(monkeypatch) -> None:
    import platform
    import shutil
    import subprocess
    from types import SimpleNamespace

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)

    captured_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        captured_cmds.append(list(cmd))
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    assert (
        market_protocol_handler._confirm_install(
            plugin_id="demo<script>&1",
            version="1.0.0&beta",
            package_url="https://example.test/pkg.neko-plugin",
            mode="override_builtin",
        )
        is False
    )
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "--no-markup" in cmd
    text_arg = next(arg for arg in cmd if arg.startswith("--text="))
    assert "override_builtin" in text_arg


def test_invalid_query_key_with_encoded_newline_is_repr_escaped_in_logs(monkeypatch) -> None:
    from types import SimpleNamespace

    captured_errors: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(
        market_protocol_handler,
        "logger",
        SimpleNamespace(
            info=lambda *_a, **_kw: None,
            warning=lambda *_a, **_kw: None,
            error=lambda msg, *args: captured_errors.append((msg, args)),
        ),
    )

    assert market_protocol_handler.handle_uri("neko://open?bad%0AFORGED=x") == 1
    assert captured_errors
    rendered = [msg.format(*args) if args else msg for msg, args in captured_errors]
    assert all("\n" not in line and "\r" not in line for line in rendered)
    assert any("bad\\nFORGED" in line for line in rendered)
