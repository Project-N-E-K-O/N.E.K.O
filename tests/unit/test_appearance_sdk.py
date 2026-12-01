import hashlib
import os
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main_server import appearance_router
from plugin.sdk.plugin import appearance

pytestmark = pytest.mark.unit


@pytest.fixture
def appearance_host(monkeypatch, tmp_path):
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(tmp_path))
    app = FastAPI()
    app.include_router(appearance_router.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000)) as client:
        yield client


def test_no_provider_uses_native_appearance(appearance_host):
    base = "/api/appearance"
    manifest = appearance_host.get(base + "/renderer")
    assert manifest.status_code == 204
    assert "X-Neko-Appearance-Version" not in manifest.headers
    assert appearance_host.get(base + "/theme.json").json()["enabled"] is False
    assert appearance_host.get(base + "/renderer/" + appearance.RENDERER_SCRIPT).status_code == 404
    assert appearance_host.get(base + "/backgrounds/87654321.png").status_code == 404
    assert appearance_host.post("/api/theme_studio/run/apply_theme", json={}).status_code == 404


def test_lease_integrity_etag_and_shutdown(appearance_host, monkeypatch, tmp_path):
    base = "/api/appearance"
    source = tmp_path / "renderer"
    source.mkdir()
    for name, (mime, _) in appearance_router.RENDERERS.items():
        (source / name).write_bytes(b"approved fixture")
        monkeypatch.setitem(
            appearance_router.RENDERERS, name, (mime, hashlib.sha256(b"approved fixture").hexdigest()),
        )
    state = b'{"schema":1,"enabled":true,"vars":{"--nts-accent":"#1188ff"}}'
    publisher = appearance.AppearancePublisher(appearance_router.PROVIDER, source, lambda: state)
    publisher.start()
    try:
        manifest = appearance_host.get(base + "/renderer")
        assert manifest.status_code == 200
        assert manifest.headers["X-Neko-Appearance-Version"] == "1"
        snapshot = appearance_host.get(base + "/theme.json")
        assert snapshot.content == state
        assert appearance_host.get(base + "/theme.json", headers={"If-None-Match": snapshot.headers["etag"]}).status_code == 304
        stylesheet = base + "/renderer/" + appearance.RENDERER_STYLE
        assert appearance_host.get(stylesheet).content == b"approved fixture"
        (publisher.root / appearance.RENDERER_STYLE).write_text("unapproved", encoding="utf-8")
        assert appearance_host.get(base + "/renderer").status_code == 204
        assert appearance_host.get(stylesheet).status_code == 404
        expired_at = time.time() - appearance.LEASE_SECONDS - 1
        os.utime(publisher.root / "lease", (expired_at, expired_at))
        assert appearance_host.get(base + "/theme.json").json()["enabled"] is False
    finally:
        publisher.stop()
    assert appearance_host.get(base + "/theme.json").json()["enabled"] is False


def test_diagnostics_require_local_same_origin_and_are_bounded(appearance_host, tmp_path):
    root = appearance.publication_root(appearance_router.PROVIDER)
    root.mkdir(parents=True)
    (root / "lease").touch()
    url = "/api/appearance/run/loader_report"
    assert appearance_host.post(url, json={"report": {}}, headers={"Origin": "https://other.example"}).status_code == 403
    assert appearance_host.post(url, json={"report": "x" * appearance.MAX_REPORT_BYTES}).status_code == 413
    assert appearance_host.post(url, json={"report": {"version": "2"}}).status_code == 204
    assert (root / "last-report.json").read_text(encoding="utf-8") == '{"version": "2"}'


def test_web_and_electron_chat_include_sdk_only_with_host_context():
    from jinja2 import Environment, FileSystemLoader

    templates = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[2]))
    defaults = {"vrm_defaults": {}, "react_chat_asset_version": "test", "static_asset_version": "test"}
    for name in ("templates/index.html", "templates/chat.html"):
        template = templates.get_template(name)
        assert "/static/js/appearance-sdk.js" in template.render(appearance_sdk=True, **defaults)
        assert "/static/js/appearance-sdk.js" not in template.render(**defaults)
