import hashlib
import io
import json
import stat
import struct
import threading
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from PIL import Image

from main_routers import theme_packages_router
from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN
from services import theme_packages
from services.theme_packages import FORMAT_VERSION, MAX_PACKAGE_BYTES, ThemePackageError, ThemePackageStore, parse_package


def pack(*, light=None, dark=None, version=1, entries=(), materials=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps({
            "format_version": version, "id": "test", "name": "Test theme",
            "author": "Neko", "version": "1.0.0", "description": "",
        }))
        if version == 1:
            archive.writestr("theme.json", json.dumps({
                "vars": light if light is not None else {"--nts-accent": "#123abc"},
                "dark_vars": dark if dark is not None else {},
                **({"materials": materials} if materials is not None else {}),
            }))
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


def test_package_is_data_only_and_falls_back_per_mode():
    theme = parse_package(pack(light={
        "--nts-accent": "#123abc", "--nts-new-key": "ignored",
        "--chat-theme-workshop-compact-input-text": "#fff",
        "--nts-user-bubble-gradient": "linear-gradient(135deg, rgba(2, 3, 4, 0.8) 0%, #ffaabb 100%)",
        "--nts-chat-blur": "blur(8px)",
    }, dark={"--nts-ai-bubble-text": "#fff"}))
    assert theme.light["--nts-accent"] == "#123abc"
    assert theme.ignored_fields == 2
    assert "--nts-new-key" not in theme.stylesheet()
    assert "--chat-theme-workshop-compact-input-text" not in theme.stylesheet()
    assert theme.dark == {"--nts-ai-bubble-text": "#fff"}
    assert theme.stylesheet().endswith(
        ':root[data-theme="dark"]{--nts-ai-bubble-text:#fff;--nts-theme-effects:0}'
    )


def test_stylesheet_emits_theme_effects_marker_per_toggle_state():
    theme = parse_package(pack(light={"--nts-accent": "#123abc"}, dark={}))
    light_on, dark_on = theme.stylesheet(True).splitlines()
    assert light_on.endswith("--nts-theme-effects:1}")
    assert dark_on.endswith("--nts-theme-effects:1}")
    light_off, dark_off = theme.stylesheet(False).splitlines()
    assert light_off.endswith("--nts-theme-effects:0}")
    assert dark_off.endswith("--nts-theme-effects:0}")
    # The marker rides the always-emitted rules: no active package means no
    # stylesheet at all, so the frontend gate fails closed on its own.
    assert theme.light is not None and "--nts-theme-effects" in "".join(theme.stylesheet().splitlines())



def test_resource_pack_overrides_only_named_fields_and_modes():
    data = pack(version=2, entries=[
        ("assets/", b""),
        ("assets/neko/ui/composer.json", json.dumps({
            "light": {"background": "#336699", "border": "#224466", "future_property": "ignored"},
            "dark": {"text": "#fff", "future_property": "ignored"},
        })),
        ("assets/neko/ui/typography.json", '{"light":{"family":"Georgia, serif"}}'),
        ("assets/neko/ui/future-surface.json", '{"light":{"background":"#fff"}}'),
    ])
    theme = parse_package(data)
    assert theme.light == {
        "--nts-input-bg": "#336699", "--nts-input-border": "#224466", "--nts-font-family": "Georgia, serif",
    }
    assert theme.dark == {"--nts-input-text": "#fff"}
    assert theme.ignored_fields == 2
    assert "future" not in theme.stylesheet()


@pytest.mark.parametrize(("version", "path", "content"), [
    (1, "assets/neko/ui/composer.json", "{}"),
    (2, "theme.json", '{"vars":{},"dark_vars":{}}'),
    (2, "assets/neko/ui/composer.css", ""),
    (2, "assets/neko/ui/composer.json", '{"light":{"background":"invalid"}}'),
    (2, "assets/neko/ui/composer.json", '{"light":[]}'),
    (2, "assets/neko/ui/chat.json", '{"light":{"image":"images/missing.png"}}'),
    (2, "assets/neko/ui/typography.json", '{"light":{"line_height":1.6}}'),
])
def test_resource_format_validates_layout_and_known_values(version, path, content):
    with pytest.raises(ThemePackageError, match="invalid"):
        parse_package(pack(version=version, entries=[(path, content)]))


def test_resource_pack_resolves_packaged_image(monkeypatch):
    monkeypatch.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_PIXELS", 1)
    picture = io.BytesIO()
    Image.new("RGB", (3, 2), "#552244").save(picture, format="PNG")
    theme = parse_package(pack(version=2, entries=[
        ("assets/neko/ui/chat.json", '{"dark":{"image":"images/wall.png","image_fit":"contain"}}'),
        ("images/wall.png", picture.getvalue()),
    ]))
    assert theme.light == {}
    assert theme.dark == {"--nts-chat-bg-image": "wall.png", "--nts-chat-bg-fit": "contain"}
    assert theme.images["wall.png"] == (picture.getvalue(), "image/png")
    assert f'/api/theme-packages/image/{theme.info["sha256"]}/wall.png' in theme.stylesheet()


@pytest.mark.parametrize(("image_format", "extension", "mime"), [
    ("GIF", "gif", "image/gif"),
    ("PNG", "png", "image/png"),
    ("WEBP", "webp", "image/webp"),
], ids=["gif", "apng", "webp"])
def test_packaged_animation_preserves_bytes_and_enforces_both_limits(monkeypatch, image_format, extension, mime):
    picture = io.BytesIO()
    first = Image.new("RGB", (3, 2), "#552244")
    second = Image.new("RGB", (3, 2), "#339966")
    first.save(picture, format=image_format, save_all=True, append_images=[second], duration=100, loop=0)
    filename = f"wall.{extension}"
    image_bytes = picture.getvalue()
    archive = pack(
        light={"--nts-chat-bg-image": f'url("images/{filename}")'},
        entries=[(f"images/{filename}", image_bytes)],
    )
    monkeypatch.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_FRAMES", 2)
    monkeypatch.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_PIXELS", 12)
    assert parse_package(archive).images[filename] == (image_bytes, mime)

    with monkeypatch.context() as limits:
        limits.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_FRAMES", 1)
        with pytest.raises(ThemePackageError, match="^tooLarge$"):
            parse_package(archive)

    monkeypatch.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_PIXELS", 11)
    with pytest.raises(ThemePackageError, match="^tooLarge$"):
        parse_package(archive)


@pytest.fixture
def apng_with_poster():
    picture = io.BytesIO()
    poster = Image.new("RGB", (3, 2), "#552244")
    frames = [Image.new("RGB", poster.size, color) for color in ("#339966", "#222266")]
    poster.save(picture, format="PNG", save_all=True, default_image=True, append_images=frames, duration=100, loop=0)
    return picture.getvalue()


def test_packaged_apng_counts_separate_poster(monkeypatch, apng_with_poster):
    archive = pack(entries=[("images/wall.png", apng_with_poster)])
    monkeypatch.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_FRAMES", 3)
    monkeypatch.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_PIXELS", 18)
    assert parse_package(archive).images["wall.png"] == (apng_with_poster, "image/png")

    monkeypatch.setattr(theme_packages, "_MAX_ANIMATED_IMAGE_FRAMES", 2)
    with pytest.raises(ThemePackageError, match="^tooLarge$"):
        parse_package(archive)


def test_packaged_apng_rejects_inconsistent_declared_frame_count(apng_with_poster):
    offset = apng_with_poster.index(b"acTL")
    # Declare three animation frames where the file has two and a separate poster.
    control = struct.pack(">4sII", b"acTL", 3, 0)
    chunk = control + struct.pack(">I", zlib.crc32(control))
    image_bytes = apng_with_poster[:offset] + chunk + apng_with_poster[offset + len(chunk):]
    with Image.open(io.BytesIO(image_bytes)) as image:
        assert image.n_frames == 4
        image.verify()
    with pytest.raises(ThemePackageError, match="^invalid$"):
        parse_package(pack(entries=[("images/wall.png", image_bytes)]))


def workshop_pack(theme, entries=()):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("theme.json", json.dumps({
            "schema_version": 1, "name": "Workshop export", "light": {}, "dark": {}, **theme,
        }))
        for filename, content in entries:
            archive.writestr(filename, content)
    return data.getvalue()


def test_workshop_import_retains_supported_settings_and_reports_others():
    picture = io.BytesIO()
    Image.new("RGB", (1, 1), "#552244").save(picture, format="PNG")
    data = workshop_pack({
        "light": {
            "surface": "#112233", "background_image": "wall.png", "blur_px": 0,
            "panel_opacity": 0.25, "bubble_opacity": 0.3,
            "gradients": {"surface": {"angle": 160, "stops": [["#11223380", 0], ["#445566", 1]]}},
            "chrome": {
                "radii": {"bubble": 40, "window": 15},
                "surfaces": {"composer": {"bg": "#112233", "border": "#224466", "text": "#ffffff"}},
            },
        },
        "material": {"preset": "liquid", "quality": "ultra"},
    }, [("wall.png", picture.getvalue())])
    theme = parse_package(data)
    assert theme.info["name"] == "Workshop export"
    assert theme.light == {
        "--nts-chat-bg": "#112233", "--nts-chat-bg-image": "wall.png", "--nts-chat-blur": "none",
        "--nts-chat-opacity": "0.25", "--nts-chat-gradient": "linear-gradient(160deg, #11223380 0%, #445566 100%)",
        "--nts-bubble-radius": "40px", "--nts-shell-radius": "15px",
        "--nts-input-bg": "#112233", "--nts-input-border": "#224466",
        "--nts-input-text": "#ffffff",
    }
    assert theme.dark == {}
    assert theme.ignored_fields == 2
    assert theme.images["wall.png"][1] == "image/png"
    assert f'/api/theme-packages/image/{theme.info["sha256"]}/wall.png' in theme.stylesheet()


def test_workshop_import_accepts_numeric_and_string_line_height():
    theme = parse_package(workshop_pack({
        "light": {"chrome": {"font": {"size": 15, "line_height": 1.6}}},
        "dark": {"chrome": {"font": {"line_height": "1.75"}}},
    }))
    assert theme.light == {"--nts-font-size": "15px", "--nts-line-height": "1.6"}
    assert theme.dark == {"--nts-line-height": "1.75"}


@pytest.mark.parametrize("line_height", [True, 0.79, 3.01, float("inf"), "1.6px"])
def test_workshop_import_rejects_invalid_line_height(line_height):
    with pytest.raises(ThemePackageError, match="invalid"):
        parse_package(workshop_pack({"light": {"chrome": {"font": {"line_height": line_height}}}}))


@pytest.mark.parametrize(("surface", "composer", "input_colors"), [
    ("#123", {}, {"--chat-theme-workshop-compact-input-text": "#fff"}),
    (None, {}, {}),
    ("#123", {"bg": "#234"}, {"--nts-input-bg": "#234", "--nts-input-text": "#fff"}),
    (None, {"bg": "#234"}, {"--nts-input-bg": "#234", "--nts-input-text": "#fff"}),
    ("#123", {"text": "#ddf"}, {"--nts-input-text": "#ddf"}),
    ("#123", {"bg": "#234", "text": "#ddf"}, {"--nts-input-bg": "#234", "--nts-input-text": "#ddf"}),
])
def test_workshop_import_pairs_composer_text_with_themed_background(surface, composer, input_colors):
    theme = parse_package(workshop_pack({
        "light": {
            "surface": surface, "text": "#fff",
            "chrome": {"bubble_text": {"assistant": "#abc"}, "surfaces": {"composer": composer}},
        },
        "dark": {"text": "#111"},
    }))
    assert theme.light == {
        **({"--nts-chat-bg": surface} if surface is not None else {}),
        "--nts-ai-bubble-text": "#abc", "--nts-user-bubble-text": "#fff",
        **input_colors,
    }
    assert theme.dark == {"--nts-ai-bubble-text": "#111", "--nts-user-bubble-text": "#111"}


@pytest.mark.parametrize(("theme", "entries", "error"), [
    ({"schema_version": 2}, (), "newer"),
    ({"light": {"background_image": "images/missing.png"}}, (), "invalid"),
    ({"light": {"background_image": "wall.png"}}, (("wall.png", b"not an image"),), "invalid"),
    (
        {"light": {"gradients": {"panel": {"angle": 90, "stops": [["#112233", 1], ["#445566", 0]]}}}},
        (),
        "invalid",
    ),
    ({"light": {"blur_px": True}}, (), "invalid"),
])
def test_workshop_import_validates_images_schema_and_values(theme, entries, error):
    with pytest.raises(ThemePackageError, match=error):
        parse_package(workshop_pack(theme, entries))


def test_package_preserves_chat_appearance_settings():
    light = {
        "--nts-chat-panel-bg": "rgba(255, 251, 245, 0.34)",
        "--nts-font-family": 'Georgia, "宋体", serif',
        "--nts-font-size": "0.94rem",
        "--nts-line-height": "1.8",
        "--nts-shadow": "0 14px 34px rgba(107, 62, 32, 0.16), inset 0 -2px #224466",
        "--nts-panel-glow-color": "#5fb8e8",
        "--nts-panel-glow-strength": "0.55",
        "--nts-panel-glow-size": "26px",
    }
    dark = {"--nts-shadow": "none", "--nts-font-family": "system-ui, sans-serif"}
    theme = parse_package(pack(light=light, dark=dark, materials={"enabled": False}))
    assert theme.light == light
    assert theme.dark == dark
    assert theme.ignored_fields == 0


@pytest.mark.parametrize(("key", "value"), [
    ("--nts-font-family", "Arial; color:red"),
    ("--nts-font-family", "url(https://neko.test/font)"),
    ("--nts-font-family", "'unclosed"),
    ("--nts-font-family", "123, monospace"),
    ("--nts-font-family", "-12px, serif"),
    ("--nts-font-family", "inherit, serif"),
    ("--nts-font-size", "200px"),
    ("--nts-line-height", "0"),
    ("--nts-shadow", "0 2px 1000px #fff"),
    ("--nts-shadow", "0 0 -4px #fff"),
    ("--nts-shadow", "0 #fff 2px"),
    ("--nts-shadow", "0 2px url(https://neko.test/a)"),
    ("--nts-panel-glow-strength", "1.1"),
    ("--nts-panel-glow-size", "200px"),
])
def test_rejects_invalid_extra_chat_appearance_settings(key, value):
    with pytest.raises(ThemePackageError, match="invalid"):
        parse_package(pack(light={key: value}))


def test_font_family_allows_quoted_digit_names_and_generic_fallback():
    family = '"123", Noto Sans, 宋体, monospace'
    assert parse_package(pack(light={"--nts-font-family": family})).light["--nts-font-family"] == family


def test_package_counts_ignored_fields_once_across_palettes_and_warns_for_materials():
    theme = parse_package(pack(
        light={"--nts-future-veil": "1"},
        dark={"--nts-future-veil": "0", "--nts-future-glow": "0.3"},
        materials={"enabled": True},
    ))
    assert theme.ignored_fields == 3
    assert theme.light == theme.dark == {}


def test_advanced_glass_and_glow_require_opt_in_for_the_selected_package(tmp_path):
    theme_bytes = pack(
        light={
            "--nts-glass-filter": "blur(12px) saturate(150%)",
            "--nts-panel-glow-pulse": "0.5",
            "--nts-panel-glow-speed": "3200ms",
            "--nts-panel-glow-color": "#fafafa",
            "--nts-panel-gradient": "linear-gradient(90deg, #000, #fff)",
        },
        dark={"--nts-panel-glow-pulse": "0"},
    )
    store = ThemePackageStore(tmp_path)
    digest = hashlib.sha256(theme_bytes).hexdigest()
    store.install(theme_bytes, digest)
    store.set_active_package(digest)
    package, enabled = store.active_selection()
    assert not enabled
    assert "--nts-chat-panel-gradient:linear-gradient" in package.stylesheet()
    assert "--nts-glass-filter" not in package.stylesheet()
    assert "--chat-theme-glow-animation" not in package.stylesheet()
    store.set_active_package(digest, True)
    package, enabled = store.active_selection()
    light, dark = package.stylesheet(enabled).splitlines()
    assert enabled and "--chat-theme-glow-animation:neko-package-glow" in light
    assert "--nts-glass-filter:blur(12px) saturate(150%)" in light
    assert "--chat-theme-glow-animation" not in dark
    store.set_active_package(None, True)
    assert store.active_selection() == (None, False)


def test_package_emits_only_consumed_chrome_tokens_and_pairs_compact_text_per_mode():
    theme = parse_package(pack(
        light={"--nts-ai-bubble-text": "#fff"},
        dark={
            "--nts-chat-bg": "#fff",
            "--nts-ai-bubble-text": "#161616",
            "--nts-chrome-surface": "#fff",
            "--nts-chrome-ink": "#161616",
            "--nts-chrome-bg": "#ddd",
            "--nts-chrome-surface-2": "#ddd",
            "--nts-chrome-ink-sub": "#161616",
            "--nts-chrome-border": "#161616",
            "--nts-accent-ink": "#161616",
            "--nts-accent-on": "#161616",
            "--nts-accent-soft": "#161616",
        },
    ))
    assert theme.dark == {
        "--nts-chat-bg": "#fff", "--nts-ai-bubble-text": "#161616",
        "--nts-chrome-surface": "#fff", "--nts-chrome-ink": "#161616",
    }
    light, dark = theme.stylesheet().splitlines()
    assert "--chat-theme-compact-text" not in light
    assert "--chat-theme-compact-text:var(--nts-ai-bubble-text)" in dark


def test_package_bridges_opacity_only_in_the_mode_that_sets_it():
    theme = parse_package(pack(light={"--nts-chat-opacity": "0"}, dark={}))
    light, dark = theme.stylesheet().splitlines()
    assert "--neko-chat-opacity-factor:var(--nts-chat-opacity)!important" in light
    assert "--neko-chat-opacity-factor" not in dark


@pytest.mark.parametrize("value", [
    "#abc; color:red", "var(--x)", "rgb(255,0,1000)", "url(https://neko.test/a)",
    "rgb(100%, 0, 0)", "rgba(255, 0%, 0, 0.5)",
])
def test_rejects_invalid_typed_tokens(value):
    with pytest.raises(ThemePackageError, match="invalid"):
        parse_package(pack(light={"--nts-accent": value}))


@pytest.mark.parametrize("value", ["rgb(255, 0, 0)", "rgb(100%, 0%, 0%)", "rgba(100%, 0%, 0%, .5)", "rgba(255, 0, 0, 50%)"])
def test_accepts_consistent_rgb_channels_and_independent_alpha(value):
    assert parse_package(pack(light={"--nts-accent": value})).light["--nts-accent"] == value


@pytest.mark.parametrize("path", ["../outside.png", "images/../outside.png", "images\\outside.png", "page.js", "theme.css"])
def test_rejects_unrecognized_archive_paths(path):
    with pytest.raises(ThemePackageError, match="invalid"):
        parse_package(pack(entries=[(path, b"")]))


def test_rejects_links_case_collisions_and_wrong_image_type():
    link = zipfile.ZipInfo("images/link.png")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    for entries in [
        [(link, b"target")],
        [("images/one.png", b"x"), ("images/ONE.png", b"x")],
        [("images/one.png", b"<svg></svg>")],
    ]:
        with pytest.raises(ThemePackageError, match="invalid"):
            parse_package(pack(entries=entries))


def test_rejects_oversized_and_newer_packages():
    for data in [
        bytes(MAX_PACKAGE_BYTES + 1),
        pack(entries=[("images/big.png", bytes(4 * 1024 * 1024 + 1))]),
        pack(entries=[(f"images/img{i}.png", b"") for i in range(299)]),
        pack(entries=[(f"images/img{i}.png", bytes(4 * 1024 * 1024)) for i in range(7)]),
    ]:
        with pytest.raises(ThemePackageError, match="tooLarge"):
            parse_package(data)
    with pytest.raises(ThemePackageError, match="newer"):
        parse_package(pack(version=FORMAT_VERSION + 1))


def test_image_is_rebound_to_package_and_must_exist():
    picture = io.BytesIO()
    Image.new("RGB", (1, 1), "#552244").save(picture, format="PNG")
    light = {"--nts-chat-bg-image": 'url("images/a.png")'}
    with pytest.raises(ThemePackageError, match="invalid"):
        parse_package(pack(light=light))
    theme = parse_package(pack(light=light, entries=[("images/a.png", picture.getvalue())]))
    assert theme.images["a.png"][1] == "image/png"
    assert f'/api/theme-packages/image/{theme.info["sha256"]}/a.png' in theme.stylesheet()
    with pytest.raises(ThemePackageError, match="invalid"):
        parse_package(pack(entries=[("images/a.jpg", picture.getvalue())]))


def test_install_select_switch_reset_and_detect_bad_integrity(tmp_path):
    store = ThemePackageStore(tmp_path)
    first, second = pack(), pack(light={"--nts-accent": "#ffffff"})
    first_id = hashlib.sha256(first).hexdigest()
    second_id = hashlib.sha256(second).hexdigest()
    with pytest.raises(ThemePackageError, match="changed"):
        store.install(first, second_id)
    store.install(first, first_id)
    store.install(second, second_id)
    assert store.active() is None
    store.set_active_package(first_id)
    assert ThemePackageStore(tmp_path).active().light == {"--nts-accent": "#123abc"}
    store.set_active_package(second_id)
    assert ThemePackageStore(tmp_path).active().light == {"--nts-accent": "#ffffff"}
    (tmp_path / f"{second_id}.zip").write_bytes(first)
    assert store.active() is None
    store.set_active_package(None)
    assert (tmp_path / "active").read_text() == ""


def test_webgl_preference_defaults_to_on_and_persists_across_store_instances(tmp_path):
    store = ThemePackageStore(tmp_path)
    assert store.webgl_enabled() is True
    assert store.webgl_configured() is False
    store.set_webgl_enabled(False)
    assert ThemePackageStore(tmp_path).webgl_enabled() is False
    assert ThemePackageStore(tmp_path).webgl_configured() is True
    store.set_webgl_enabled(True)
    assert ThemePackageStore(tmp_path).webgl_enabled() is True
    (tmp_path / "webgl").write_text("corrupt", encoding="ascii")
    assert store.webgl_enabled() is True
    assert store.webgl_configured() is False


def test_webgl_migration_is_conditional_but_normal_writes_stay_unconditional(tmp_path):
    store = ThemePackageStore(tmp_path)
    store.migrate_webgl_enabled(False)
    assert store.webgl_enabled() is False
    assert store.webgl_configured() is True
    with pytest.raises(ThemePackageError, match="changed"):
        store.migrate_webgl_enabled(True)
    assert store.webgl_enabled() is False
    store.set_webgl_enabled(True)
    assert store.webgl_enabled() is True


def test_concurrent_webgl_migrations_have_one_winner(tmp_path):
    store = ThemePackageStore(tmp_path)
    start = threading.Barrier(2)

    def migrate(enabled):
        start.wait(timeout=5)
        try:
            store.migrate_webgl_enabled(enabled)
            return True
        except ThemePackageError as exc:
            assert str(exc) == "changed"
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(migrate, [False, True]))
    assert sorted(results) == [False, True]
    assert store.webgl_configured() is True


def test_webgl_api_is_local_strict_and_independent_of_theme_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(theme_packages_router, "_store", lambda: ThemePackageStore(tmp_path))
    app = FastAPI()
    app.include_router(theme_packages_router.router)
    base = "/api/theme-packages"
    headers = {
        "Origin": "http://127.0.0.1:48911",
        "Sec-Fetch-Site": "same-origin",
        "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
    }
    with TestClient(app, base_url="http://127.0.0.1:48911", client=("127.0.0.1", 12345)) as client:
        assert client.get(base + "/webgl").json() == {"webgl_enabled": True, "webgl_configured": False}
        assert client.put(base + "/webgl", json={"webgl_enabled": False}).status_code == 403
        assert client.put(base + "/webgl", json={"webgl_enabled": "false"}, headers=headers).status_code == 422
        assert client.put(base + "/webgl", json={"webgl_enabled": False}, headers=headers).status_code == 204
        assert client.get(base + "/webgl").json() == {"webgl_enabled": False, "webgl_configured": True}
        assert client.get(base).json() == {"packages": [], "active": None, "effects_enabled": False}
        assert client.put(base + "/webgl", json={"webgl_enabled": True}, headers=headers).status_code == 204
        assert client.get(base + "/webgl").json() == {"webgl_enabled": True, "webgl_configured": True}
    with TestClient(app, client=("203.0.113.10", 12345)) as remote:
        assert remote.get(base + "/webgl").status_code == 404


def test_webgl_migration_conflict_returns_409_and_json_cannot_bypass_normal_put(tmp_path, monkeypatch):
    monkeypatch.setattr(theme_packages_router, "_store", lambda: ThemePackageStore(tmp_path))
    app = FastAPI()
    app.include_router(theme_packages_router.router)
    base = "/api/theme-packages"
    headers = {
        "Origin": "http://127.0.0.1:48911",
        "Sec-Fetch-Site": "same-origin",
        "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
    }
    with TestClient(app, base_url="http://127.0.0.1:48911", client=("127.0.0.1", 12345)) as client:
        migrated = client.put(
            base + "/webgl?only_if_unconfigured=1",
            json={"webgl_enabled": False}, headers=headers,
        )
        assert migrated.status_code == 204
        conflict = client.put(
            base + "/webgl?only_if_unconfigured=1",
            json={"webgl_enabled": True}, headers=headers,
        )
        assert conflict.status_code == 409
        assert conflict.json() == {"error": "changed"}
        assert client.get(base + "/webgl").json() == {
            "webgl_enabled": False, "webgl_configured": True,
        }
        # The conditional switch is a route parameter, not a public JSON field:
        # an ordinary settings PUT must still replace an existing choice.
        normal = client.put(
            base + "/webgl",
            json={"webgl_enabled": True, "only_if_unconfigured": True}, headers=headers,
        )
        assert normal.status_code == 204
        assert client.get(base + "/webgl").json() == {
            "webgl_enabled": True, "webgl_configured": True,
        }


@pytest.mark.asyncio
async def test_changes_stream_carries_initial_and_latest_webgl_without_fake_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(theme_packages_router, "_store", lambda: ThemePackageStore(tmp_path))
    app = FastAPI()
    app.include_router(theme_packages_router.router)
    request = Request({"type": "http", "app": app, "headers": []})
    response = await theme_packages_router.selection_changes(request)
    events = response.body_iterator.__aiter__()
    try:
        assert await anext(events) == 'event: webgl\ndata: {"webgl_enabled": true, "webgl_configured": false}\n\n'
        assert await anext(events) == "event: selection\ndata: updated\n\n"
        # Coalesce rapid writes and always publish the latest persisted value.
        await theme_packages_router.set_webgl_enabled(
            theme_packages_router.WebGLSelection(webgl_enabled=False), request,
        )
        await theme_packages_router.set_webgl_enabled(
            theme_packages_router.WebGLSelection(webgl_enabled=True), request,
        )
        # The rapid false -> true changes coalesce back to the last emitted
        # value, so they must not produce a redundant authoritative webgl event.
        await theme_packages_router.set_active_package(
            theme_packages_router.Selection(sha256=None), request,
        )
        assert await anext(events) == "event: selection\ndata: updated\n\n"
        await theme_packages_router.set_webgl_enabled(
            theme_packages_router.WebGLSelection(webgl_enabled=False), request,
        )
        assert await anext(events) == 'event: webgl\ndata: {"webgl_enabled": false, "webgl_configured": true}\n\n'
        await theme_packages_router.set_webgl_enabled(
            theme_packages_router.WebGLSelection(webgl_enabled=True), request,
        )
        assert await anext(events) == 'event: webgl\ndata: {"webgl_enabled": true, "webgl_configured": true}\n\n'
    finally:
        await events.aclose()


def test_host_routes_require_local_same_origin_csrf_and_explicit_apply(tmp_path, monkeypatch):
    monkeypatch.setattr(theme_packages_router, "_store", lambda: ThemePackageStore(tmp_path))
    app = FastAPI()
    app.include_router(theme_packages_router.router)
    base = "/api/theme-packages"
    data = pack()
    digest = hashlib.sha256(data).hexdigest()
    headers = {
        "Origin": "http://127.0.0.1:48911",
        "Sec-Fetch-Site": "same-origin",
        "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
    }
    zip_headers = {**headers, "Content-Type": "application/zip"}
    with TestClient(app, base_url="http://127.0.0.1:48911", client=("127.0.0.1", 12345)) as client:
        assert client.post(base + "/preview", content=data).status_code == 403
        assert client.post(base + "/preview", content=data, headers={
            **zip_headers, "Origin": "http://127.0.0.1:48916", "Sec-Fetch-Site": "same-site",
        }).status_code == 403
        assert client.post(base + "/preview", content=data, headers={
            **zip_headers, "X-CSRF-Token": "invalid",
        }).status_code == 403
        preview = client.post(base + "/preview", content=data, headers=zip_headers)
        assert preview.status_code == 200
        assert preview.json()["sha256"] == digest
        assert preview.json()["ignored_fields"] == 0
        assert client.get(base).json() == {"packages": [], "active": None, "effects_enabled": False}
        assert client.post(base + "/install", params={"sha256": digest}, content=data, headers=zip_headers).status_code == 200
        assert client.get(base + "/active.css").text == ""
        assert client.put(base + "/active", json={"sha256": digest}, headers=headers).status_code == 204
        assert "#123abc" in client.get(base + "/active.css").text
        assert client.put(base + "/active", json={"sha256": None}, headers=headers).status_code == 204
        assert client.get(base + "/active.css").text == ""
    with TestClient(app, client=("203.0.113.10", 12345)) as remote:
        assert remote.get(base + "/active.css").status_code == 404
