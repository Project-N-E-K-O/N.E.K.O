from __future__ import annotations

import os
from collections.abc import Iterator
from email.utils import formatdate
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugin.core.state import state
from plugin.server.infrastructure.http_conditional import is_not_modified
from plugin.server.routes import plugin_ui

pytestmark = pytest.mark.plugin_unit

# Sample files are written with newline="\n" so the bytes on disk match the
# expected text on Windows too (text mode would turn \n into \r\n).
_JS_V1 = "console.log('v1');\n"
_JS_V2 = "console.log('v2 changed');\n"


def _bump_mtime(path: Path, seconds: int = 10) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + seconds * 1_000_000_000))


@pytest.fixture
def plugin_env(tmp_path: Path) -> Iterator[dict[str, object]]:
    plugin_dir = tmp_path / "demo_plugin"
    static_dir = plugin_dir / "static"
    i18n_dir = plugin_dir / "i18n"
    static_dir.mkdir(parents=True)
    i18n_dir.mkdir()
    config_path = plugin_dir / "plugin.toml"
    config_path.write_text("[plugin]\nid='demo'\n", encoding="utf-8", newline="\n")
    (static_dir / "index.html").write_text("<html>index</html>", encoding="utf-8", newline="\n")
    (static_dir / "main.js").write_text(_JS_V1, encoding="utf-8", newline="\n")
    (i18n_dir / "en.json").write_text('{"k": "v1"}', encoding="utf-8", newline="\n")
    (tmp_path / "secret.txt").write_text("TOP_SECRET", encoding="utf-8", newline="\n")

    meta: dict[str, object] = {
        "id": "demo",
        "config_path": str(config_path),
        "static_ui_config": {
            "enabled": True,
            "directory": str(static_dir),
            "index_file": "index.html",
        },
    }

    app = FastAPI()
    app.include_router(plugin_ui.router)

    plugins_backup = dict(state.plugins)
    with plugin_ui._I18N_BUNDLE_CACHE_LOCK:
        cache_backup = list(plugin_ui._I18N_BUNDLE_CACHE.items())
        plugin_ui._I18N_BUNDLE_CACHE.clear()
    try:
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins["demo"] = meta
        with TestClient(app) as client:
            yield {"client": client, "meta": meta, "static_dir": static_dir, "i18n_dir": i18n_dir}
    finally:
        with plugin_ui._I18N_BUNDLE_CACHE_LOCK:
            plugin_ui._I18N_BUNDLE_CACHE.clear()
            for key, value in cache_backup:
                plugin_ui._I18N_BUNDLE_CACHE[key] = value
        with state.acquire_plugins_write_lock():
            state.plugins.clear()
            state.plugins.update(plugins_backup)


def _set_cache_control(env: dict[str, object], value: str) -> None:
    meta = env["meta"]
    assert isinstance(meta, dict)
    with state.acquire_plugins_write_lock():
        meta["static_ui_config"]["cache_control"] = value
        state.plugins["demo"] = meta
        state.invalidate_snapshot_cache("plugins")


# ---- static UI files -------------------------------------------------------


def test_first_request_returns_200_with_validators_and_no_cache(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    resp = client.get("/plugin/demo/ui/main.js")
    assert resp.status_code == 200
    assert resp.text == _JS_V1
    assert resp.headers["etag"].startswith('"')
    assert resp.headers["last-modified"]
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["x-frame-options"] == "SAMEORIGIN"


def test_matching_if_none_match_returns_bodiless_304(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    etag = client.get("/plugin/demo/ui/main.js").headers["etag"]

    resp = client.get("/plugin/demo/ui/main.js", headers={"If-None-Match": etag})
    assert resp.status_code == 304
    assert resp.content == b""
    assert resp.headers["etag"] == etag
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["x-frame-options"] == "SAMEORIGIN"
    assert "content-type" not in resp.headers


def test_changed_file_returns_200_with_new_content(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    js_path: Path = plugin_env["static_dir"] / "main.js"
    old_etag = client.get("/plugin/demo/ui/main.js").headers["etag"]

    js_path.write_text(_JS_V2, encoding="utf-8", newline="\n")
    _bump_mtime(js_path)

    resp = client.get("/plugin/demo/ui/main.js", headers={"If-None-Match": old_etag})
    assert resp.status_code == 200
    assert resp.text == _JS_V2
    assert resp.headers["etag"] != old_etag


def test_same_size_change_with_new_mtime_returns_200(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    js_path: Path = plugin_env["static_dir"] / "main.js"
    old_etag = client.get("/plugin/demo/ui/main.js").headers["etag"]

    js_path.write_text(_JS_V1.replace("v1", "v9"), encoding="utf-8", newline="\n")
    _bump_mtime(js_path)

    resp = client.get("/plugin/demo/ui/main.js", headers={"If-None-Match": old_etag})
    assert resp.status_code == 200
    assert "v9" in resp.text


def test_non_matching_if_none_match_returns_200(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    resp = client.get("/plugin/demo/ui/main.js", headers={"If-None-Match": '"not-the-etag"'})
    assert resp.status_code == 200
    assert resp.text == _JS_V1


def test_if_none_match_list_weak_and_star(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    etag = client.get("/plugin/demo/ui/main.js").headers["etag"]

    for header in (
        f'"other", {etag}, "another"',
        f"W/{etag}",
        f'"other",W/{etag}',
        "*",
    ):
        resp = client.get("/plugin/demo/ui/main.js", headers={"If-None-Match": header})
        assert resp.status_code == 304, header
        assert resp.content == b""


def test_if_modified_since(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    js_path: Path = plugin_env["static_dir"] / "main.js"
    last_modified = client.get("/plugin/demo/ui/main.js").headers["last-modified"]

    resp = client.get("/plugin/demo/ui/main.js", headers={"If-Modified-Since": last_modified})
    assert resp.status_code == 304
    assert resp.content == b""

    older = formatdate(js_path.stat().st_mtime - 3600, usegmt=True)
    resp = client.get("/plugin/demo/ui/main.js", headers={"If-Modified-Since": older})
    assert resp.status_code == 200
    assert resp.text == _JS_V1

    resp = client.get("/plugin/demo/ui/main.js", headers={"If-Modified-Since": "not a date"})
    assert resp.status_code == 200


def test_if_none_match_takes_precedence_over_if_modified_since(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    last_modified = client.get("/plugin/demo/ui/main.js").headers["last-modified"]

    resp = client.get(
        "/plugin/demo/ui/main.js",
        headers={"If-None-Match": '"stale"', "If-Modified-Since": last_modified},
    )
    assert resp.status_code == 200
    assert resp.text == _JS_V1


def test_explicit_plugin_cache_control_is_kept(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    _set_cache_control(plugin_env, "public, max-age=3600")

    resp = client.get("/plugin/demo/ui/main.js")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "public, max-age=3600"

    not_modified = client.get("/plugin/demo/ui/main.js", headers={"If-None-Match": resp.headers["etag"]})
    assert not_modified.status_code == 304
    assert not_modified.headers["cache-control"] == "public, max-age=3600"


def test_index_stays_no_store(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    resp = client.get("/plugin/demo/ui/")
    assert resp.status_code == 200
    assert "index" in resp.text
    assert resp.headers["cache-control"].startswith("no-store")


def test_path_traversal_still_rejected_with_conditional_headers(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    resp = client.get(
        "/plugin/demo/ui/..%2F..%2Fsecret.txt",
        headers={"If-None-Match": "*", "If-Modified-Since": formatdate(usegmt=True)},
    )
    assert resp.status_code == 403
    assert "TOP_SECRET" not in resp.text

    missing = client.get("/plugin/demo/ui/missing.js", headers={"If-None-Match": "*"})
    assert missing.status_code == 404


# ---- i18n bundles ------------------------------------------------------------


def test_i18n_bundle_returns_304_for_matching_etag(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    first = client.get("/plugin/demo/ui-api/i18n/en.json")
    assert first.status_code == 200
    assert first.json() == {"k": "v1"}
    etag = first.headers["etag"]
    assert etag.startswith('W/"')
    assert first.headers["cache-control"] == "public, max-age=300"

    resp = client.get("/plugin/demo/ui-api/i18n/en.json", headers={"If-None-Match": etag})
    assert resp.status_code == 304
    assert resp.content == b""
    assert resp.headers["etag"] == etag
    assert resp.headers["cache-control"] == "public, max-age=300"


def test_i18n_bundle_returns_200_after_change(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    bundle: Path = plugin_env["i18n_dir"] / "en.json"
    etag = client.get("/plugin/demo/ui-api/i18n/en.json").headers["etag"]

    bundle.write_text('{"k": "v2"}', encoding="utf-8", newline="\n")
    _bump_mtime(bundle)

    resp = client.get("/plugin/demo/ui-api/i18n/en.json", headers={"If-None-Match": etag})
    assert resp.status_code == 200
    assert resp.json() == {"k": "v2"}
    assert resp.headers["etag"] != etag



def test_i18n_bundle_size_change_with_preserved_mtime_serves_new_bytes(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    bundle: Path = plugin_env["i18n_dir"] / "en.json"
    original = bundle.stat()
    first = client.get("/plugin/demo/ui-api/i18n/en.json")
    assert first.json() == {"k": "v1"}

    # Rewrite with a different size, then restore the original mtime (as an
    # unpacker that preserves timestamps would): the in-memory cache must not
    # hand back the old bytes under the new ETag.
    bundle.write_text('{"k": "v2-longer"}', encoding="utf-8", newline="\n")
    os.utime(bundle, ns=(original.st_atime_ns, original.st_mtime_ns))

    resp = client.get("/plugin/demo/ui-api/i18n/en.json")
    assert resp.status_code == 200
    assert resp.json() == {"k": "v2-longer"}
    assert resp.headers["etag"] != first.headers["etag"]

    revalidated = client.get("/plugin/demo/ui-api/i18n/en.json", headers={"If-None-Match": resp.headers["etag"]})
    assert revalidated.status_code == 304


def test_repeated_if_none_match_fields_are_combined(plugin_env) -> None:
    client: TestClient = plugin_env["client"]
    etag = client.get("/plugin/demo/ui/main.js").headers["etag"]

    resp = client.get(
        "/plugin/demo/ui/main.js",
        headers=[("If-None-Match", '"other"'), ("If-None-Match", etag)],
    )
    assert resp.status_code == 304



def test_full_response_uses_send_time_stat_when_file_replaced(plugin_env, monkeypatch) -> None:
    """A file replaced after the route's early stat must not get the old length."""
    client: TestClient = plugin_env["client"]
    js_path: Path = plugin_env["static_dir"] / "main.js"
    replacement = "console.log('replaced with a longer body');\n"
    real_conditional_response = plugin_ui.conditional_response

    def _replace_then_check(request, response):
        js_path.write_text(replacement, encoding="utf-8", newline="\n")
        _bump_mtime(js_path)
        return real_conditional_response(request, response)

    monkeypatch.setattr(plugin_ui, "conditional_response", _replace_then_check)
    resp = client.get("/plugin/demo/ui/main.js")
    assert resp.status_code == 200
    assert resp.text == replacement
    assert resp.headers["content-length"] == str(len(replacement.encode()))


def _i18n_etag(path: Path) -> str:
    stat = path.stat()
    return f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'


def test_i18n_bundle_replaced_during_read_gets_matching_etag(plugin_env, monkeypatch) -> None:
    client: TestClient = plugin_env["client"]
    bundle: Path = plugin_env["i18n_dir"] / "en.json"
    real_read_bytes = Path.read_bytes
    replaced = []

    def _read_then_replace(self: Path) -> bytes:
        data = real_read_bytes(self)
        if self == bundle.resolve() and not replaced:
            replaced.append(True)
            bundle.write_text('{"k": "v2-replaced"}', encoding="utf-8", newline="\n")
            _bump_mtime(bundle)
        return data

    monkeypatch.setattr(Path, "read_bytes", _read_then_replace)
    resp = client.get("/plugin/demo/ui-api/i18n/en.json")
    assert resp.status_code == 200
    assert resp.json() == {"k": "v2-replaced"}
    assert resp.headers["etag"] == _i18n_etag(bundle)
    cached = plugin_ui._I18N_BUNDLE_CACHE[bundle.resolve()]
    assert cached[1] == b'{"k": "v2-replaced"}'


def test_i18n_bundle_that_keeps_changing_is_not_cached_or_tagged(plugin_env, monkeypatch) -> None:
    client: TestClient = plugin_env["client"]
    bundle: Path = plugin_env["i18n_dir"] / "en.json"
    real_read_bytes = Path.read_bytes

    def _read_then_touch(self: Path) -> bytes:
        data = real_read_bytes(self)
        if self == bundle.resolve():
            _bump_mtime(bundle, seconds=1)
        return data

    monkeypatch.setattr(Path, "read_bytes", _read_then_touch)
    resp = client.get("/plugin/demo/ui-api/i18n/en.json")
    assert resp.status_code == 200
    assert resp.json() == {"k": "v1"}
    assert "etag" not in resp.headers
    assert resp.headers["cache-control"] == "no-store"
    assert bundle.resolve() not in plugin_ui._I18N_BUNDLE_CACHE


# ---- helper ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("request_headers", "expected"),
    [
        ({}, False),
        ({"if-none-match": '"abc"'}, True),
        ({"if-none-match": 'W/"abc"'}, True),
        ({"if-none-match": '"x", "abc"'}, True),
        ({"if-none-match": '"x", "y"'}, False),
        ({"if-none-match": "*"}, True),
        ({"if-none-match": ""}, False),
        ({"if-modified-since": "Mon, 01 Jan 2024 00:00:00 GMT"}, True),
        ({"if-modified-since": "Sun, 31 Dec 2023 23:59:59 GMT"}, False),
        ({"if-modified-since": "garbage"}, False),
        ({"if-none-match": '"x"', "if-modified-since": "Mon, 01 Jan 2024 00:00:00 GMT"}, False),
        # Commas inside a quoted tag belong to the tag; "*" there is not a wildcard.
        ({"if-none-match": '"a,*,b"'}, False),
        ({"if-none-match": '"a,abc"'}, False),
        ({"if-none-match": '"a,*,b", "abc"'}, True),
        # asctime() and RFC 850 dates are valid HTTP dates in UTC.
        ({"if-modified-since": "Mon Jan  1 00:00:00 2024"}, True),
        ({"if-modified-since": "Sunday, 31-Dec-23 23:59:59 GMT"}, False),
        ({"if-modified-since": "Monday, 01-Jan-24 00:00:00 GMT"}, True),
        # A date later than the server clock is invalid and ignored.
        ({"if-modified-since": "Fri, 01 Jan 2100 00:00:00 GMT"}, False),
        # Only the three HTTP-date forms are accepted; anything else is ignored.
        ({"if-modified-since": "Mon, 01 Jan 2024 00:00:00 BOGUS"}, False),
        ({"if-modified-since": "Mon, 01 Jan 2024 00:00:00 EST"}, False),
        ({"if-modified-since": "Mon, 01 Jan 2024 00:00:00 UTC"}, False),
        ({"if-modified-since": "Mon, 01 Jan 2024 01:00:00 +0100"}, False),
        ({"if-modified-since": "Mon, 01 Jan 2024 00:00:00"}, False),
        # Trailing or embedded junk after a valid-looking prefix.
        ({"if-modified-since": "Mon, 01 Jan 2024 00:00:00 BOGUS 2024"}, False),
        ({"if-modified-since": "Mon, 01 Jan 2024 00:00:00 GMT junk"}, False),
        ({"if-modified-since": "Mon Jan  1 00:00:00 BOGUS 2024"}, False),
        # Out-of-range fields must not raise.
        ({"if-modified-since": "Fri, 31 Feb 2023 00:00:00 GMT"}, False),
        ({"if-modified-since": "Mon, 01 Jan 2024 25:00:00 GMT"}, False),
        ({"if-modified-since": "Fri, 31 Dec 9999 23:59:59 GMT"}, False),
    ],
)
def test_is_not_modified(request_headers: dict[str, str], expected: bool) -> None:
    response_headers = {"etag": '"abc"', "last-modified": "Mon, 01 Jan 2024 00:00:00 GMT"}
    assert is_not_modified(request_headers, response_headers) is expected


def test_is_not_modified_weak_current_etag() -> None:
    assert is_not_modified({"if-none-match": '"abc"'}, {"etag": 'W/"abc"'}) is True
    assert is_not_modified({"if-none-match": 'W/"abc"'}, {"etag": 'W/"abc"'}) is True
    assert is_not_modified({"if-none-match": 'W/"abd"'}, {"etag": 'W/"abc"'}) is False


def test_conditional_response_only_applies_to_get_and_head() -> None:
    from fastapi.responses import Response
    from starlette.requests import Request

    from plugin.server.infrastructure.http_conditional import conditional_response

    def _request(method: str) -> Request:
        return Request({
            "type": "http",
            "method": method,
            "path": "/",
            "headers": [(b"if-none-match", b'"abc"')],
        })

    original = Response(content=b"body", headers={"ETag": '"abc"'})
    assert conditional_response(_request("POST"), original) is original
    assert conditional_response(_request("GET"), original).status_code == 304
    assert conditional_response(_request("HEAD"), original).status_code == 304
