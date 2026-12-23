"""Regression tests for built-in static assets and their legacy URLs."""
from __future__ import annotations

import mimetypes
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from utils.static_assets import (
    LEGACY_APP_SHELL_ALIASES,
    LEGACY_STATIC_ASSET_ALIASES,
    BuiltinStaticFilesMixin,
    register_stylesheet_mime_type,
    resolve_legacy_static_asset_path,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = REPO_ROOT / "static"

CANONICAL_RETIRED_GIF_PATHS = {
    "assets/cat-resources/appearance/dev_neko/action/cat-idle-cat-play-1.gif",
    "assets/cat-resources/appearance/dev_neko/action/cat-idle-cat1-eat.gif",
    *(f"assets/cat-resources/appearance/dev_neko/click/cat-idle-cat{tier}-click.gif" for tier in range(1, 4)),
    *(f"assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-{index}.gif" for index in range(1, 6)),
    *(f"assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat{tier}.gif" for tier in range(1, 4)),
}


class _BuiltinStaticFiles(BuiltinStaticFilesMixin, StaticFiles):
    pass


@pytest.fixture(scope="module")
def client():
    app = FastAPI()
    app.mount("/static", _BuiltinStaticFiles(directory=str(STATIC_DIR)), name="static")
    return TestClient(app)


def test_webp_mime_type_is_registered_independently_of_the_host_os():
    assert mimetypes.guess_type("cat-idle-cat1.webp")[0] == "image/webp"


@pytest.mark.parametrize("stylesheet", ["index.css", "api_key_settings.css"])
@pytest.mark.parametrize("host_mime", ["application/x-css", "text/plain"])
def test_builtin_stylesheets_ignore_host_mime_mapping(client, monkeypatch, stylesheet, host_mime):
    monkeypatch.setitem(mimetypes.types_map, ".css", host_mime)
    register_stylesheet_mime_type()
    response = client.get(f"/static/css/{stylesheet}?v=1760000000")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/css; charset=utf-8"
    assert response.content == (STATIC_DIR / "css" / stylesheet).read_bytes()


def test_aliases_only_cover_removed_files_and_point_at_existing_ones():
    assert LEGACY_STATIC_ASSET_ALIASES
    for legacy, current in LEGACY_STATIC_ASSET_ALIASES.items():
        # A real file at the old path would be silently shadowed by the alias.
        assert not (STATIC_DIR / legacy).exists(), legacy
        assert (STATIC_DIR / current).is_file(), current


def test_all_retired_canonical_gif_urls_have_webp_aliases():
    assert CANONICAL_RETIRED_GIF_PATHS <= LEGACY_STATIC_ASSET_ALIASES.keys()
    for legacy in CANONICAL_RETIRED_GIF_PATHS:
        assert LEGACY_STATIC_ASSET_ALIASES[legacy] == f"{legacy[:-4]}.webp"


def test_sample_pngtuber_manifest_labels_migrated_webp_assets_correctly():
    import json

    model_path = STATIC_DIR / "pngtuber-test/sample-pngtuber-model/model.json"
    manifest = json.loads(model_path.read_text(encoding="utf-8"))["asset_manifest"]
    migrated = [entry for entry in manifest if str(entry.get("file", "")).endswith(".webp")]
    assert len(migrated) == 7
    assert all(entry.get("format") == "webp" for entry in migrated)
    assert all("GIF" not in entry.get("purpose", "") for entry in migrated)


def test_aliases_point_at_the_same_stemmed_registry_resource():
    # New registry media without a retired twin need no alias; only check that
    # every alias lands on a live registry URL for the same logical asset.
    from tests.static_app_parts import read_path_or_parts

    registry = read_path_or_parts(STATIC_DIR / "avatar/avatar-ui-buttons/cat-resource-registry.js")
    registry_paths = set(re.findall(r"/static/(assets/cat-resources/[^'\"]+)", registry))
    for legacy, current in LEGACY_STATIC_ASSET_ALIASES.items():
        assert current in registry_paths, current
        assert Path(legacy).stem == Path(current).stem, legacy


def test_resolver_accepts_windows_separators_and_leaves_other_paths_alone():
    current = LEGACY_STATIC_ASSET_ALIASES["assets/neko-idle/cat-idle-cat2.gif"]
    assert resolve_legacy_static_asset_path("assets\\neko-idle\\cat-idle-cat2.gif") == current
    assert resolve_legacy_static_asset_path("assets/neko-idle/cat1-question-mark.png") == (
        "assets/neko-idle/cat1-question-mark.png"
    )


@pytest.mark.parametrize("legacy", sorted(LEGACY_STATIC_ASSET_ALIASES))
def test_legacy_url_serves_the_migrated_file(client, legacy):
    response = client.get(f"/static/{legacy}")
    assert response.status_code == 200
    assert response.content == (STATIC_DIR / LEGACY_STATIC_ASSET_ALIASES[legacy]).read_bytes()


@pytest.mark.parametrize(
    ("legacy", "filename"),
    [
        ("app/app-crop.js", "neko-crop-overlay.iife.js"),
        ("app/app-screen-inspection.js", "neko-screen-inspection.js"),
    ],
)
def test_legacy_clients_load_app_shell_assets_without_a_second_source(tmp_path, legacy, filename):
    from utils.frontend_outputs import APP_SHELL_REQUIRED_FILES

    assert filename in APP_SHELL_REQUIRED_FILES
    assert not (STATIC_DIR / legacy).exists()
    current = f"dist/app-shell/{filename}"
    assert LEGACY_APP_SHELL_ALIASES[legacy] == current
    assert resolve_legacy_static_asset_path(legacy.replace("/", "\\")) == current

    # The CI unit-test checkout need not have built the frontend yet.
    destination = tmp_path / current
    destination.parent.mkdir(parents=True)
    destination.write_text("/* app-shell */", encoding="utf-8")
    app = FastAPI()
    app.mount("/static", _BuiltinStaticFiles(directory=str(tmp_path)), name="static")
    response = TestClient(app).get(f"/static/{legacy}?v=pc-system-crop-test")
    assert response.status_code == 200
    assert response.content == destination.read_bytes()


def test_unaliased_missing_file_is_still_404(client):
    assert client.get("/static/assets/neko-idle/cat-idle-cat9.gif").status_code == 404
    assert client.get("/static/assets/neko-idle/cat1-question-mark.png").status_code == 200


def test_main_server_static_root_keeps_cache_policy_for_aliased_urls():
    from app.main_server.web_app import StaticRootFiles

    app = FastAPI()
    app.mount("/static", StaticRootFiles(directory=str(STATIC_DIR)), name="static")
    legacy = "assets/neko-idle/cat-idle-cat1.gif"
    response = TestClient(app).get(f"/static/{legacy}?v=1760000000")
    assert response.status_code == 200
    assert response.content == (STATIC_DIR / LEGACY_STATIC_ASSET_ALIASES[legacy]).read_bytes()
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize(
    ("relative_path", "class_name"),
    [("app/main_server/web_app.py", "StaticRootFiles")],
)
def test_static_root_mounts_use_the_builtin_assets_mixin(relative_path, class_name):
    source = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    assert re.search(rf"class {class_name}\(BuiltinStaticFilesMixin, \w*StaticFiles\)", source)
    assert re.search(rf'app\.mount\("/static", {class_name}\(', source)
