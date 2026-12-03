# -*- coding: utf-8 -*-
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

"""Tests for the host-managed ``.neko-theme`` package store and HTTP API.

The host (not the editor plugin) validates, unpacks, stores and serves theme
packages. These tests cover package validation (positive and negative),
import idempotency, activation/reset semantics, the four API endpoints, the
local/CSRF auth gates, the material compiler regression values, and that the
host renderer resources always load on loopback pages.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.templating import Jinja2Templates

from app.main_server import appearance_runtime, theme_material, theme_store
from main_routers import pages_router
from main_routers.system_router import _shared

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63f8ffff3f0300050001ff9f4a9e0000000049454e44ae426082"
)

CSRF_TOKEN = "unit-test-csrf-token"
LOCAL_ORIGIN = {"Origin": "http://127.0.0.1", "X-CSRF-Token": CSRF_TOKEN}

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
_IMAGE_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_MATERIAL_NAME_RE = re.compile(r"^--neko-material-[a-z0-9-]{1,48}$")
_CSS_VAR_RE = re.compile(r"var\((--neko-material-[a-z0-9-]+)")
_MATERIAL_FORBIDDEN = (";", "{", "}", "<", ">", "/*", "@import", "expression(", "url(", "image-set(", "javascript:")


def _read_theme_json(package: bytes) -> bytes:
    """Return the raw ``theme.json`` bytes stored inside a package."""
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        return archive.read("theme.json")


def _build_package(
    *,
    name: str = "Unit Theme",
    light: dict | None = None,
    dark: dict | None = None,
    material: dict | None = None,
    images: list[tuple[str, bytes]] | None = None,
    extra_entries: list[tuple[str, bytes]] | None = None,
    theme_json_bytes: bytes | None = None,
) -> bytes:
    """Assemble an in-memory ``.neko-theme`` package for tests."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if theme_json_bytes is not None:
            archive.writestr("theme.json", theme_json_bytes)
        else:
            document = {
                "schema_version": 1,
                "name": name,
                "light": light if light is not None else {"accent": "#3366ff"},
                "dark": dark if dark is not None else {"accent": "#66aaff"},
                "material": material,
            }
            if document["material"] is None:
                del document["material"]
            archive.writestr("theme.json", json.dumps(document))
        for image_name, payload in images or []:
            archive.writestr(image_name, payload)
        for entry_name, payload in extra_entries or []:
            archive.writestr(entry_name, payload)
    return buffer.getvalue()


def _full_package() -> bytes:
    return _build_package(
        name="Full Theme",
        light={
            "accent": "#3366ff",
            "surface": "#f8fafc",
            "text": "#0f172a",
            "assistant_bubble": "#eef2ff",
            "user_bubble": "#dbeafe",
            "tint": "#ffffff",
            "panel_opacity": 0.92,
            "bubble_opacity": 0.75,
            "blur_px": 12,
            "background_image": "light.png",
        },
        dark={
            "accent": "#93c5fd",
            "surface": "#0b1120",
            "text": "#e2e8f0",
            "assistant_bubble": "#111827",
            "user_bubble": "#1e3a5f",
            "panel_opacity": 0.88,
            "blur_px": 16,
            "background_image": "dark.png",
        },
        material={"preset": "liquid", "quality": "ultra"},
        images=[("light.png", PNG_BYTES), ("dark.png", PNG_BYTES)],
    )


@pytest.fixture()
def store_root(tmp_path, monkeypatch):
    """Redirect the theme store into a throwaway directory."""
    monkeypatch.setattr(theme_store, "get_config_manager", lambda: SimpleNamespace(app_docs_dir=str(tmp_path)))
    return tmp_path / theme_store.THEME_DIRECTORY_NAME


@pytest.fixture()
def csrf_token(monkeypatch):
    monkeypatch.setattr(_shared, "AUTOSTART_CSRF_TOKEN", CSRF_TOKEN)
    return CSRF_TOKEN


@pytest.fixture()
def api_client(store_root):
    app = FastAPI()
    app.include_router(appearance_runtime.router)
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000))


@pytest.fixture()
def remote_api_client(store_root):
    app = FastAPI()
    app.include_router(appearance_runtime.router)
    return TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.3", 40000))


def _import(client: TestClient, data: bytes, filename: str = "theme.neko-theme") -> object:
    return client.post(
        "/api/appearance/themes/import",
        files={"package": (filename, data, "application/octet-stream")},
        headers=LOCAL_ORIGIN,
    )


# ---------------------------------------------------------------------------
# Package validation
# ---------------------------------------------------------------------------


def test_package_validation_accepts_a_valid_package(store_root):
    result = theme_store.import_package(_full_package())
    expected_id = hashlib.sha256(_full_package()).hexdigest()
    assert result == {"theme_id": expected_id, "name": "Full Theme"}

    theme_dir = store_root / expected_id
    assert (theme_dir / "theme.json").is_file()
    assert (theme_dir / "snapshot.json").is_file()
    stored = json.loads((theme_dir / "theme.json").read_text(encoding="utf-8"))
    assert stored["name"] == "Full Theme"
    # Image names are normalized to content ids in the stored document.
    assert _IMAGE_ID_RE.match(stored["light"]["background_image_id"])
    assert _IMAGE_ID_RE.match(stored["dark"]["background_image_id"])

    image_id = hashlib.sha256(PNG_BYTES).hexdigest()
    assert (store_root / "assets" / f"{image_id}.png").is_file()
    assets_index = json.loads((store_root / "assets" / "index.json").read_text(encoding="utf-8"))
    assert assets_index[image_id] == {"ext": ".png", "mime": "image/png"}

    index = json.loads((store_root / "index.json").read_text(encoding="utf-8"))
    assert index["active"] == expected_id


def test_package_without_material_omits_material_section(store_root):
    data = _build_package()
    theme_store.import_package(data)
    snapshot = theme_store.active_snapshot()
    assert snapshot is not None
    assert "material" not in snapshot


def test_package_with_null_material_omits_material_section(store_root):
    data = _build_package(material=None)
    theme_store.import_package(data)
    assert "material" not in theme_store.active_snapshot()


@pytest.mark.parametrize(
    "reason,build",
    [
        pytest.param("not_a_theme_package", lambda: b"", id="empty"),
        pytest.param("not_a_theme_package", lambda: b"plain bytes, not a zip", id="not-zip"),
        pytest.param(
            "package_too_large",
            lambda: b"\0" * (theme_store.MAX_PACKAGE_BYTES + 1),
            id="oversize",
        ),
        pytest.param("bad_zip", lambda: _build_package(extra_entries=[("../evil.png", b"x")]), id="traversal"),
        pytest.param("bad_zip", lambda: _build_package(extra_entries=[("/abs/path.png", b"x")]), id="absolute"),
        pytest.param("bad_zip", lambda: _build_package(extra_entries=[("folder/", b"")]), id="directory"),
        pytest.param(
            "bad_zip",
            lambda: _build_package(images=[("a.png", b"x")] * 9),
            id="too-many-entries",
        ),
        pytest.param("theme_json_invalid", lambda: _build_package(theme_json_bytes=b"\xff\xfe\x00"), id="not-utf8"),
        pytest.param("theme_json_invalid", lambda: _build_package(theme_json_bytes=b"not json"), id="not-json"),
        pytest.param(
            "theme_json_invalid",
            lambda: _build_package(theme_json_bytes=json.dumps({"name": "x"}).encode()),
            id="missing-fields",
        ),
        pytest.param(
            "theme_json_invalid",
            lambda: _build_package(
                theme_json_bytes=json.dumps(
                    {"schema_version": 2, "name": "x", "light": {}, "dark": {}}
                ).encode()
            ),
            id="wrong-schema-version",
        ),
        pytest.param("theme_json_invalid", lambda: _build_package(light={"accent": "3366ff"}), id="color-no-hash"),
        pytest.param("theme_json_invalid", lambda: _build_package(light={"accent": "#33ff"}), id="color-bad-length"),
        pytest.param("theme_json_invalid", lambda: _build_package(light={"oops": "#3366ff"}), id="unknown-field"),
        pytest.param("theme_json_invalid", lambda: _build_package(name=""), id="empty-name"),
        pytest.param("theme_json_invalid", lambda: _build_package(name="x" * 65), id="long-name"),
        pytest.param("theme_json_invalid", lambda: _build_package(light={"panel_opacity": 1.5}), id="opacity-high"),
        pytest.param("theme_json_invalid", lambda: _build_package(light={"blur_px": 25}), id="blur-high"),
        pytest.param(
            "theme_json_invalid",
            lambda: _build_package(light={"background_image": "theme.json"}),
            id="background-image-reserved",
        ),
        pytest.param(
            "theme_json_invalid",
            lambda: _build_package(light={"background_image": "../x.png"}),
            id="background-image-traversal",
        ),
        pytest.param(
            "theme_json_invalid",
            lambda: _build_package(material={"preset": "gold", "quality": "high"}),
            id="material-unknown-preset",
        ),
        pytest.param(
            "theme_json_invalid",
            lambda: _build_package(material={"preset": "liquid", "quality": "medium"}),
            id="material-unknown-quality",
        ),
        pytest.param(
            "theme_json_invalid",
            lambda: _build_package(material={"preset": "liquid", "quality": "high", "opacity": 0.5}),
            id="material-extra-field",
        ),
        pytest.param("image_missing", lambda: _build_package(light={"background_image": "bg.png"}), id="image-missing"),
        pytest.param(
            "image_unreferenced",
            lambda: _build_package(extra_entries=[("extra.png", b"x")]),
            id="image-unreferenced",
        ),
        pytest.param(
            "unsupported_image",
            lambda: _build_package(light={"background_image": "bg.txt"}, images=[("bg.txt", b"x")]),
            id="unsupported-image",
        ),
        pytest.param(
            "image_too_large",
            lambda: _build_package(
                light={"background_image": "big.png"},
                images=[("big.png", b"\0" * (theme_store.MAX_IMAGE_BYTES + 1))],
            ),
            id="image-too-large",
        ),
    ],
)
def test_package_validation_rejects_bad_packages(store_root, reason, build):
    with pytest.raises(theme_store.ThemeValidationError) as excinfo:
        theme_store.import_package(build())
    assert excinfo.value.reason == reason


# ---------------------------------------------------------------------------
# Import idempotency, activation, reset
# ---------------------------------------------------------------------------


def test_import_is_idempotent_and_switches_activation(store_root):
    first = _build_package(name="First Theme")
    second = _build_package(name="Second Theme")

    result_one = theme_store.import_package(first)
    result_two = theme_store.import_package(second)
    result_again = theme_store.import_package(first)

    assert result_one["theme_id"] == result_again["theme_id"]
    assert result_one["theme_id"] != result_two["theme_id"]

    themes = {entry["id"]: entry for entry in theme_store.list_themes()}
    assert set(themes) == {result_one["theme_id"], result_two["theme_id"]}
    assert themes[result_one["theme_id"]]["active"] is True
    assert themes[result_one["theme_id"]]["name"] == "First Theme"
    assert themes[result_two["theme_id"]]["active"] is False

    snapshot = theme_store.active_snapshot()
    assert snapshot is not None
    assert snapshot["light"]["accent"] == "#3366ff"


def test_reset_clears_activation_but_keeps_stored_themes(store_root):
    result = theme_store.import_package(_build_package())
    theme_store.reset()
    assert theme_store.active_theme_id() is None
    assert theme_store.active_snapshot() is None
    themes = theme_store.list_themes()
    assert [entry["id"] for entry in themes] == [result["theme_id"]]
    assert themes[0]["active"] is False


# ---------------------------------------------------------------------------
# API: /theme.json
# ---------------------------------------------------------------------------


def test_theme_json_returns_204_without_active_theme(api_client):
    response = api_client.get("/api/appearance/theme.json")
    assert response.status_code == 204
    assert response.content == b""


def test_theme_json_returns_200_with_active_theme(api_client, csrf_token):
    data = _full_package()
    assert _import(api_client, data).status_code == 200

    response = api_client.get("/api/appearance/theme.json")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-neko-appearance-version"] == "1"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"

    snapshot = response.json()
    assert snapshot["version"] == 1
    assert snapshot["light"]["accent"] == "#3366ff"
    assert snapshot["dark"]["accent"] == "#93c5fd"
    assert snapshot["light"]["panel_opacity"] == 0.92
    assert snapshot["light"]["blur_px"] == 12
    assert _IMAGE_ID_RE.match(snapshot["light"]["background_image_id"])
    assert snapshot["material"]["preset"] == "liquid"
    assert snapshot["material"]["quality"] == "ultra"


def test_theme_json_rejects_remote_clients(remote_api_client):
    assert remote_api_client.get("/api/appearance/theme.json").status_code == 403


def test_theme_json_answers_304_for_revalidation(api_client, csrf_token):
    assert _import(api_client, _full_package()).status_code == 200

    first = api_client.get("/api/appearance/theme.json")
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert etag.startswith('"') and etag.endswith('"')
    assert _IMAGE_ID_RE.match(etag[1:-1])

    # Same validator -> 304 with an empty body.
    revalidated = api_client.get(
        "/api/appearance/theme.json", headers={"If-None-Match": etag}
    )
    assert revalidated.status_code == 304
    assert revalidated.content == b""
    assert revalidated.headers["etag"] == etag

    # List syntax and "*" behave like standard HTTP.
    assert api_client.get(
        "/api/appearance/theme.json", headers={"If-None-Match": f'"deadbeef", {etag}'}
    ).status_code == 304
    assert api_client.get(
        "/api/appearance/theme.json", headers={"If-None-Match": "*"}
    ).status_code == 304

    # A stale validator (and no validator at all) still serves the full body.
    assert api_client.get(
        "/api/appearance/theme.json", headers={"If-None-Match": '"deadbeef"'}
    ).status_code == 200
    assert api_client.get("/api/appearance/theme.json").status_code == 200


def test_theme_json_etag_is_stable_and_tracks_content(api_client, csrf_token):
    assert _import(api_client, _full_package()).status_code == 200
    etag = api_client.get("/api/appearance/theme.json").headers["etag"]

    # Re-importing the same package is idempotent: same content, same validator.
    assert _import(api_client, _full_package()).status_code == 200
    assert api_client.get("/api/appearance/theme.json").headers["etag"] == etag

    # Switching to different content invalidates the old validator.
    other = _build_package(name="Other Theme", light={"accent": "#ff6633"})
    assert _import(api_client, other).status_code == 200
    changed = api_client.get("/api/appearance/theme.json")
    assert changed.status_code == 200
    assert changed.headers["etag"] != etag
    assert changed.json()["light"]["accent"] == "#ff6633"

    # ...and reset answers 204 regardless of any validator.
    assert api_client.post(
        "/api/appearance/themes/reset", headers=LOCAL_ORIGIN
    ).status_code == 200
    assert api_client.get(
        "/api/appearance/theme.json", headers={"If-None-Match": etag}
    ).status_code == 204


def test_active_snapshot_payload_is_cached_until_the_file_changes(api_client, csrf_token, monkeypatch):
    """A warm poll must not re-read the snapshot body: only its stamp is checked."""
    assert _import(api_client, _full_package()).status_code == 200
    first = theme_store.active_snapshot_payload()
    assert first is not None
    _snapshot, body, etag = first
    assert body and etag.startswith('"')

    reads = []
    real_read_bytes = Path.read_bytes

    def counting_read_bytes(self):
        reads.append(str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    second = theme_store.active_snapshot_payload()
    assert second is not None
    assert second[1] == body
    assert second[2] == etag
    assert reads == []

    # Different content on disk invalidates the cached body and validator.
    other = _build_package(name="Other Theme", light={"accent": "#123456"})
    assert _import(api_client, other).status_code == 200
    third = theme_store.active_snapshot_payload()
    assert third is not None
    assert third[2] != etag
    assert third[1] != body


# ---------------------------------------------------------------------------
# API: /themes/import auth and error mapping
# ---------------------------------------------------------------------------


def test_import_requires_csrf_token(api_client):
    response = api_client.post(
        "/api/appearance/themes/import",
        files={"package": ("theme.neko-theme", _build_package(), "application/octet-stream")},
        headers={"Origin": "http://127.0.0.1"},
    )
    assert response.status_code == 403
    body = response.json()
    assert body["success"] is False
    assert body["reason"] == "csrf_validation_failed"


def test_import_rejects_foreign_origin(api_client, csrf_token):
    response = api_client.post(
        "/api/appearance/themes/import",
        files={"package": ("theme.neko-theme", _build_package(), "application/octet-stream")},
        headers={"Origin": "http://evil.example", "X-CSRF-Token": CSRF_TOKEN},
    )
    assert response.status_code == 403
    assert response.json()["reason"] == "csrf_validation_failed"


def test_import_rejects_remote_clients(remote_api_client, csrf_token):
    response = remote_api_client.post(
        "/api/appearance/themes/import",
        files={"package": ("theme.neko-theme", _build_package(), "application/octet-stream")},
        headers=LOCAL_ORIGIN,
    )
    assert response.status_code == 403
    assert response.json()["reason"] == "not_local"


def test_import_rejects_wrong_suffix(api_client, csrf_token):
    response = _import(api_client, _build_package(), filename="theme.zip")
    assert response.status_code == 400
    assert response.json() == {"success": False, "reason": "not_a_theme_package"}


def test_import_maps_validation_reasons(api_client, csrf_token):
    response = _import(api_client, b"not a zip")
    assert response.status_code == 400
    assert response.json() == {"success": False, "reason": "not_a_theme_package"}

    response = _import(
        api_client,
        _build_package(theme_json_bytes=json.dumps({"schema_version": 1}).encode()),
    )
    assert response.status_code == 400
    assert response.json() == {"success": False, "reason": "theme_json_invalid"}


def test_import_succeeds_and_reports_theme(api_client, csrf_token, store_root):
    data = _full_package()
    response = _import(api_client, data)
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["theme_id"] == hashlib.sha256(data).hexdigest()
    assert body["name"] == "Full Theme"


# ---------------------------------------------------------------------------
# API: /themes/reset and /themes
# ---------------------------------------------------------------------------


def test_reset_endpoint_clears_activation(api_client, csrf_token):
    assert _import(api_client, _build_package()).status_code == 200
    response = api_client.post("/api/appearance/themes/reset", headers=LOCAL_ORIGIN)
    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert api_client.get("/api/appearance/theme.json").status_code == 204


def test_reset_endpoint_requires_csrf(api_client):
    response = api_client.post("/api/appearance/themes/reset", headers={"Origin": "http://127.0.0.1"})
    assert response.status_code == 403


def test_themes_listing_reports_active_theme(api_client, csrf_token):
    _import(api_client, _build_package(name="Listed Theme"))
    response = api_client.get("/api/appearance/themes")
    assert response.status_code == 200
    listing = response.json()
    assert listing == [
        {
            "id": hashlib.sha256(_build_package(name="Listed Theme")).hexdigest(),
            "name": "Listed Theme",
            "active": True,
        }
    ]


def test_themes_listing_rejects_remote_clients(remote_api_client):
    assert remote_api_client.get("/api/appearance/themes").status_code == 403


# ---------------------------------------------------------------------------
# API: /bg/{image_id}
# ---------------------------------------------------------------------------


def test_background_image_endpoint_serves_stored_asset(api_client, csrf_token):
    _import(api_client, _full_package())
    image_id = hashlib.sha256(PNG_BYTES).hexdigest()
    response = api_client.get(f"/api/appearance/bg/{image_id}")
    assert response.status_code == 200
    assert response.content == PNG_BYTES
    assert response.headers["content-type"].startswith("image/png")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "immutable" in response.headers["cache-control"]
    assert "max-age=31536000" in response.headers["cache-control"]


@pytest.mark.parametrize(
    "image_id",
    [
        "zzzz",
        "123",
        "../../etc/passwd",
        "..%2f..%2fetc%2fpasswd",
        "a" * 64,  # well-formed but unknown
    ],
)
def test_background_image_endpoint_rejects_bad_ids(api_client, image_id):
    assert api_client.get(f"/api/appearance/bg/{image_id}").status_code == 404


def test_background_image_endpoint_rejects_remote_clients(remote_api_client):
    image_id = "0" * 64
    assert remote_api_client.get(f"/api/appearance/bg/{image_id}").status_code == 403


# ---------------------------------------------------------------------------
# Snapshot shape vs the frontend loader contract
# ---------------------------------------------------------------------------


def test_snapshot_fields_match_frontend_loader_patterns(api_client, csrf_token):
    _import(api_client, _full_package())
    snapshot = api_client.get("/api/appearance/theme.json").json()

    allowed = {
        "accent", "surface", "text", "assistant_bubble", "user_bubble", "tint",
        "panel_opacity", "bubble_opacity", "blur_px", "background_image_id",
    }
    for mode in ("light", "dark"):
        assert set(snapshot[mode]) <= allowed
        for key in ("accent", "surface", "text", "assistant_bubble", "user_bubble", "tint"):
            if key in snapshot[mode]:
                assert _COLOR_RE.match(snapshot[mode][key]), (mode, key)
        for key in ("panel_opacity", "bubble_opacity"):
            if key in snapshot[mode]:
                assert 0.0 <= snapshot[mode][key] <= 1.0
        if "blur_px" in snapshot[mode]:
            assert isinstance(snapshot[mode]["blur_px"], int)
            assert 0 <= snapshot[mode]["blur_px"] <= 24
        if "background_image_id" in snapshot[mode]:
            assert _IMAGE_ID_RE.match(snapshot[mode]["background_image_id"])

    material = snapshot["material"]
    assert set(material) == {"light", "dark", "preset", "quality"}
    for mode in ("light", "dark"):
        for name, value in material[mode].items():
            assert _MATERIAL_NAME_RE.match(name), name
            assert isinstance(value, str)
            assert 0 < len(value) <= 400
            lowered = value.lower()
            assert not any(forbidden in lowered for forbidden in _MATERIAL_FORBIDDEN)
        # All px tokens respect the host clamps. spot-radius keeps the plugin
        # parameter range (<=600) because the spotlight gradient sizes with it.
        for name, value in material[mode].items():
            for token in value.split(" "):
                if token.endswith("px") and token != "px":
                    number = float(token[:-2])
                    if name in theme_material._RADIUS_VAR_NAMES:
                        limit = 40.0
                    elif name == "--neko-material-spot-radius":
                        limit = 600.0
                    else:
                        limit = 80.0
                    assert number <= limit, (name, value)


def test_material_light_and_dark_differ_only_in_bg():
    material = theme_material.build_material("liquid", "balanced")
    assert set(material["light"]) == set(material["dark"])
    differing = {name for name in material["light"] if material["light"][name] != material["dark"][name]}
    assert differing == {"--neko-material-bg"}


# ---------------------------------------------------------------------------
# Material compiler regression values
# ---------------------------------------------------------------------------


def test_material_liquid_ultra_regression_published_values():
    material = theme_material.build_material("liquid", "ultra")
    light = material["light"]
    # 30 (blur) * 1.65 (blurLevel=high) = 49.5, then ultra * 1.15 -> 56.92.
    assert light["--neko-material-blur"] == "56.92px"
    # dispWidth 1.5 * (1 + 42/60) = 2.55, then ultra * 1.15 -> 2.93.
    assert light["--neko-material-disp-blur"] == "2.93px"
    # lens-blur = refractBlur 26 * 0.9 = 23.4 (not quality-scaled).
    assert light["--neko-material-lens-blur"] == "23.4px"
    # Dye gradient with liquid preset colors and liquid-gain alphas.
    assert light["--neko-material-dye"] == (
        "linear-gradient(135deg, rgba(191, 232, 255, 0.325), rgba(216, 200, 255, 0.173))"
    )
    # bg = tint * opacity * tintStrength; dark mixes the tint towards (16, 20, 28).
    assert light["--neko-material-bg"] == "rgba(255, 255, 255, 0.17)"
    assert material["dark"]["--neko-material-bg"] == "rgba(107, 109, 114, 0.17)"
    # Drift keyframes are renamed to the host animation names.
    assert light["--neko-material-anim"].startswith("neko-material-drift ")
    assert light["--neko-material-anim"].endswith(" infinite")
    # Spot gradient references the host variable names inside the value.
    assert "var(--neko-material-spot-radius)" in light["--neko-material-spot"]
    assert "var(--neko-material-mx, 50%)" in light["--neko-material-spot"]
    # Radii come from the preset untouched (within the 40px clamp).
    assert light["--neko-material-radius"] == "26px"
    assert light["--neko-material-radius-dialog"] == "30px"


def test_material_liquid_ultra_regression_compiler_values():
    materials = dict(theme_material.PRESETS["liquid"])
    materials["quality"] = "ultra"
    light, dark = theme_material.compile_materials(materials)
    # Ultra quality scaling of raw param/derived variables.
    assert light["--nts-mt-shadow-blur"] == "50.6px"  # 44 * 1.15
    assert light["--nts-mt-refract-blur"] == "29.9px"  # 26 * 1.15
    assert light["--nts-mt-ambient"] == "rgba(223, 239, 255, 0.234)"  # 0.4*0.45*1.3
    assert light["--nts-mt-inner"] == "rgba(255, 255, 255, 0.468)"  # 0.6*0.6*1.3
    assert light["--nts-mt-edge"] == "rgba(255, 255, 255, 0.725)"  # 0.62*0.9*1.3
    assert dark["--nts-mt-shadow-blur"] == light["--nts-mt-shadow-blur"]


def test_material_saver_quality_gates_expensive_layers():
    material = theme_material.build_material("liquid", "saver")
    light = material["light"]
    assert light["--neko-material-anim"] == "none"
    assert light["--neko-material-blur"] == "24.75px"  # 49.5 * 0.5
    assert light["--neko-material-spot"] == "none"
    assert light["--neko-material-ambient-img"] == "none"
    assert light["--neko-material-inner-img"] == "none"
    assert light["--neko-material-sheen-img"] == "none"
    assert light["--neko-material-noise-img"] == "none"


def test_material_publishes_exactly_the_consumed_variable_set():
    css = (REPO_ROOT / "static" / "css" / "neko-appearance-material.css").read_text(encoding="utf-8")
    consumed = set(_CSS_VAR_RE.findall(css))
    consumed = {name for name in consumed if not name.startswith("--neko-material-c-") and not name.endswith("-c")}
    # ``underlay`` is host-owned: it is bound per surface to a --neko-appearance-*
    # gradient, so no preset ever publishes it.
    consumed.discard("--neko-material-underlay")
    expected = consumed | {"--neko-material-spot-radius"}
    assert set(theme_material.PUBLISHED_VAR_NAMES) == expected

    for preset in theme_material.PRESET_IDS:
        for quality in theme_material.QUALITY_MODES:
            material = theme_material.build_material(preset, quality)
            for mode in ("light", "dark"):
                assert set(material[mode]) <= set(theme_material.PUBLISHED_VAR_NAMES)
                assert material["preset"] == preset
                assert material["quality"] == quality


def test_material_px_clamps():
    clamp = theme_material._clamp_px_tokens
    assert clamp("120px", "--neko-material-blur") == "80px"
    assert clamp("120px", "--neko-material-radius") == "40px"
    assert clamp("120px", "--neko-material-radius-card") == "40px"
    # Multi-token values clamp each px token independently.
    assert clamp("0 120px 60px 2px", "--neko-material-shadow") == "0 80px 60px 2px"
    # spot-radius is a gradient radius, exempt from the generic clamp.
    assert clamp("300px", "--neko-material-spot-radius") == "300px"


def test_material_rejects_unknown_preset_and_quality():
    with pytest.raises(ValueError):
        theme_material.build_material("gold", "high")
    with pytest.raises(ValueError):
        theme_material.build_material("liquid", "medium")


# ---------------------------------------------------------------------------
# Host renderer resources always load on pages
# ---------------------------------------------------------------------------


@pytest.fixture()
def pages_client(monkeypatch):
    templates = Jinja2Templates(directory=REPO_ROOT)
    monkeypatch.setattr(pages_router, "get_templates", lambda: templates)
    app = FastAPI()
    app.include_router(pages_router.router)
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000))


@pytest.mark.parametrize("path", ["/", "/chat", "/chat_full"])
def test_loopback_pages_always_load_host_renderer(pages_client, path):
    response = pages_client.get(path)
    assert response.status_code == 200
    body = response.text
    assert "/static/js/host-appearance.js" in body
    assert "/static/css/neko-appearance-material.css" in body


@pytest.mark.parametrize(
    "template_name",
    ["api_key_settings", "memory_browser", "cloudsave_manager", "voice_clone", "voice_identity"],
)
def test_unrelated_pages_do_not_load_host_renderer(template_name):
    content = (REPO_ROOT / "templates" / f"{template_name}.html").read_text(encoding="utf-8")
    assert "/static/js/host-appearance.js" not in content
    assert "/static/css/neko-appearance-material.css" not in content


# ---------------------------------------------------------------------------
# Background paint chain (migrated from the old private-channel test)
# ---------------------------------------------------------------------------


def test_theme_background_image_is_painted_by_the_host():
    material_css = (REPO_ROOT / "static" / "css" / "neko-appearance-material.css").read_text(encoding="utf-8")
    assert "var(--neko-appearance-background_image_id, none) !important" in material_css

    dark_css = (REPO_ROOT / "static" / "css" / "dark-mode.css").read_text(encoding="utf-8")
    pattern = re.compile(
        r':root\[data-neko-appearance~="surface"\]\[data-neko-appearance~="background_image_id"\]\s*'
        r"(?P<selector>[^{]*)\{(?P<body>[^}]*)\}"
    )
    match = pattern.search(dark_css)
    assert match is not None, "dark-mode.css is missing the background image paint rule"
    body = match.group("body")
    assert "background-color: transparent" in body
    assert "--neko-appearance-background_image_id" in body
    assert "--neko-appearance-panel_opacity" in body
    assert "background-size: cover" in body
    assert ".chat-window .message-list" in match.group("selector")


# ---------------------------------------------------------------------------
# Gradients
# ---------------------------------------------------------------------------

GRADIENT_THEME = {
    "surface": {
        "angle": 160,
        "stops": [["#fff8f0", 0.0], ["#fcebd8", 0.55], ["#f7ddc2", 1.0]],
    },
    "panel": {
        "angle": 165,
        "stops": [["#fffbf5d1", 0.0], ["#f7dec7b8", 1.0]],
    },
    "assistant_bubble": {
        "angle": 135,
        "stops": [["#fffbf5f0", 0.0], ["#fffbf5b8", 1.0]],
    },
    "user_bubble": {
        "angle": 135,
        "stops": [["#e28d58", 0.0], ["#be693d", 1.0]],
    },
}


def test_package_carries_structured_gradients(store_root):
    """A package may paint its surfaces with its own stops, as pure data."""
    light = {"surface": "#fdf3e8", "accent": "#c96a32", "gradients": GRADIENT_THEME}
    dark = {"surface": "#1b1310", "gradients": {"surface": GRADIENT_THEME["surface"]}}
    theme_store.import_package(_build_package(name="Gradient Theme", light=light, dark=dark))

    snapshot = theme_store.active_snapshot()
    assert snapshot is not None
    assert snapshot["light"]["gradients"] == GRADIENT_THEME
    assert snapshot["dark"]["gradients"] == {"surface": GRADIENT_THEME["surface"]}
    # Alpha survives as the 8-digit hex the host paints with; no studio
    # variable name is part of the payload.
    assert snapshot["light"]["gradients"]["panel"]["stops"][0] == ["#fffbf5d1", 0.0]


def test_long_gradients_fit_the_theme_json_budget(store_root):
    """Four gradients on both sides stay well inside the 8 KiB manifest cap."""
    light = {"gradients": GRADIENT_THEME}
    dark = {"gradients": GRADIENT_THEME}
    package = _build_package(name="Big Theme", light=light, dark=dark)
    theme_json = _read_theme_json(package)
    assert len(theme_json) < theme_store.MAX_THEME_JSON_BYTES
    theme_store.import_package(package)
    assert theme_store.active_snapshot()["light"]["gradients"] == GRADIENT_THEME


@pytest.mark.parametrize(
    "gradients",
    [
        pytest.param({"bogus": GRADIENT_THEME["surface"]}, id="unknown-slot"),
        pytest.param({"surface": {"angle": 361, "stops": [["#fff", 0], ["#000", 1]]}}, id="angle-too-big"),
        pytest.param({"surface": {"angle": -1, "stops": [["#fff", 0], ["#000", 1]]}}, id="angle-negative"),
        pytest.param({"surface": {"angle": 10, "stops": [["#ffffff", 0]]}}, id="too-few-stops"),
        pytest.param(
            {"surface": {"angle": 10, "stops": [["#ffffff", index / 6] for index in range(7)]}},
            id="too-many-stops",
        ),
        pytest.param(
            {"surface": {"angle": 10, "stops": [["#ffffff", 0.9], ["#000000", 0.1]]}},
            id="unordered-stops",
        ),
        pytest.param(
            {"surface": {"angle": 10, "stops": [["rgba(0, 0, 0, 0.5)", 0], ["#000000", 1]]}},
            id="function-colour",
        ),
        pytest.param({"surface": {"angle": 10, "stops": [["#ffffff", 1.5], ["#000000", 1]]}}, id="offset-range"),
        pytest.param({"surface": {"angle": "10", "stops": [["#ffffff", 0], ["#000000", 1]]}}, id="angle-string"),
        pytest.param({"surface": {"stops": [["#ffffff", 0], ["#000000", 1]]}}, id="angle-missing"),
        pytest.param({"surface": ["#ffffff", 0, "#000000", 1]}, id="not-an-object"),
    ],
)
def test_package_validation_rejects_bad_gradients(store_root, gradients):
    """Anything the renderer could not compile drops the whole package."""
    with pytest.raises(theme_store.ThemeValidationError):
        theme_store.import_package(_build_package(name="Bad", light={"gradients": gradients}))
    assert theme_store.active_snapshot() is None


def test_gradient_renderer_and_paint_layers_are_wired():
    """The loader compiles stops, and both paint paths consume the variables."""
    script = (REPO_ROOT / "static" / "js" / "host-appearance.js").read_text(encoding="utf-8")
    assert "const gradientSlots = ['surface', 'panel', 'assistant_bubble', 'user_bubble'];" in script
    assert "function gradientValues(palette)" in script
    assert "linear-gradient(' + angle + 'deg, ' + parts.join(', ') + ')" in script

    dark_css = (REPO_ROOT / "static" / "css" / "dark-mode.css").read_text(encoding="utf-8")
    assert 'data-neko-appearance~="surface_gradient"' in dark_css
    assert "var(--neko-appearance-surface_gradient, none)" in dark_css
    assert "var(--neko-appearance-panel_gradient, none)" in dark_css
    assert "var(--neko-appearance-assistant_bubble_gradient)" in dark_css
    assert "var(--neko-appearance-user_bubble_gradient)" in dark_css

    material_css = (REPO_ROOT / "static" / "css" / "neko-appearance-material.css").read_text(encoding="utf-8")
    assert "var(--neko-material-underlay, none)" in material_css
    for slot in ("surface", "panel", "user_bubble", "assistant_bubble"):
        assert f"--neko-material-underlay: var(--neko-appearance-{slot}_gradient, none)" in material_css


CHROME_THEME = {
    "radii": {"window": 22, "panel": 26, "bubble": 18, "control": 14},
    "shadow": {"x": 0, "y": 14, "blur": 34, "spread": 0, "color": "#00000029"},
    "borders": {
        "panel": {"color": "#eed7bd", "width": 1},
        "assistant_bubble": {"color": "#eed7bd", "width": 1},
        "user_bubble": {"color": "#b85c2c8c", "width": 1.5},
    },
    "surfaces": {
        "composer": {"bg": "#fffbf59e", "border": "#c96a3257", "text": "#3b2a1b"},
        "button": {"bg": "#fffbf58c", "text": "#3b2a1b"},
        "send": {"bg": "#c96a32", "text": "#101418"},
        "topbar": {"bg": "#fffbf5eb", "text": "#3b2a1b"},
    },
    "bubble_text": {"user": "#101418", "assistant": "#3b2a1b"},
    "scrollbar": {"track": "#fffbf54c", "thumb": "#c96a3273"},
    "font": {"size": 14, "family": 'Georgia, "Songti SC", serif'},
}


def test_package_carries_themes_own_chrome(store_root):
    """Radii, elevation, outlines, fills, scrollbar and font travel as data."""
    light = {"surface": "#fdf3e8", "chrome": CHROME_THEME}
    theme_store.import_package(_build_package(name="Chrome Theme", light=light, dark={}))

    snapshot = theme_store.active_snapshot()
    assert snapshot is not None
    assert snapshot["light"]["chrome"] == CHROME_THEME
    # A companion mode may state nothing and paint nothing.
    assert "chrome" not in snapshot["dark"]


def test_full_chrome_and_gradients_fit_the_theme_json_budget(store_root):
    """The richest real preset states every section and still fits 8 KiB."""
    palette = {"surface": "#fdf3e8", "gradients": GRADIENT_THEME, "chrome": CHROME_THEME}
    package = _build_package(name="Rich Theme", light=palette, dark=palette)
    theme_json = _read_theme_json(package)
    assert len(theme_json) < theme_store.MAX_THEME_JSON_BYTES
    theme_store.import_package(package)
    stored = theme_store.active_snapshot()
    assert stored["light"]["chrome"] == CHROME_THEME
    assert stored["dark"]["gradients"] == GRADIENT_THEME


@pytest.mark.parametrize(
    "chrome",
    [
        {**CHROME_THEME, "bubble_text": {"system": "#ffffff"}},
        pytest.param({"radii": {"hud": 12}}, id="unknown-radius-slot"),
        pytest.param({"radii": {"window": 41}}, id="radius-too-big"),
        pytest.param({"radii": {"window": -1}}, id="radius-negative"),
        pytest.param({"shadow": {"x": 0, "y": 4, "blur": 8, "spread": 0, "color": "rgba(0,0,0,0.2)"}}, id="shadow-function-colour"),
        pytest.param({"shadow": {"blur": 81, "color": "#00000029"}}, id="shadow-blur-too-big"),
        pytest.param({"borders": {"panel": {"color": "#eed7bd", "width": 5}}}, id="border-too-wide"),
        pytest.param({"borders": {"panel": {"color": "none"}}}, id="border-bad-colour"),
        pytest.param({"surfaces": {"composer": {}}}, id="empty-surface"),
        pytest.param({"surfaces": {"hud": {"bg": "#ffffff"}}}, id="unknown-surface-slot"),
        pytest.param({"font": {"size": 10}}, id="font-too-small"),
        pytest.param({"font": {"family": 'Inter; color: red'}}, id="font-injection"),
        pytest.param({"sparkle": True}, id="unknown-section"),
        pytest.param({}, id="empty-chrome"),
    ],
)
def test_package_validation_rejects_bad_chrome(store_root, chrome):
    """A chrome value the renderer could not paint drops the whole package."""
    with pytest.raises(theme_store.ThemeValidationError):
        theme_store.import_package(_build_package(name="Bad", light={"chrome": chrome}))
    assert theme_store.active_snapshot() is None


def test_chrome_renderer_and_paint_layers_are_wired():
    script = (REPO_ROOT / "static" / "js" / "host-appearance.js").read_text(encoding="utf-8")
    assert "const chromeRadiusSlots = ['window', 'panel', 'bubble', 'control'];" in script
    assert "function chromeValues(palette)" in script
    assert "values.set('border_' + slot + '_w', border.width + 'px');" in script
    assert "values.set('font_size', font.size + 'px');" in script

    dark_css = (REPO_ROOT / "static" / "css" / "dark-mode.css").read_text(encoding="utf-8")
    for token in (
        "radius_window",
        "radius_panel",
        "radius_bubble",
        "radius_control",
        "border_user_bubble",
        "composer_bg",
        "send_bg",
        "topbar_text",
        "scrollbar_thumb",
        "font_family",
    ):
        assert f'data-neko-appearance~="{token}"' in dark_css
    # Outlines must stay inside the box: a border would reflow the window.
    assert "inset 0 0 0 var(--neko-appearance-border_panel_w, 1px)" in dark_css
