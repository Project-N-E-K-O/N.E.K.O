"""Theme share card: PNG rendering and its browser-download entry.

``export_share_card`` must hand the PNG back to the panel (base64 + mime +
filename, like ``export_to_file``) without writing export files, and the
renderer must survive machines without any of the candidate fonts and theme
names in any script.
"""

import base64
import io

import pytest
from PIL import Image

import theme_studio
from theme_studio import share_card
from theme_studio import service as ts_service


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(theme_studio, "_service", None)
    monkeypatch.setattr(theme_studio, "_service_started", False)
    monkeypatch.setattr(theme_studio, "_app_exiting", False)
    monkeypatch.setattr(theme_studio, "_data_dir_override", tmp_path / "data")
    service = theme_studio.startup_service()
    yield service
    theme_studio.shutdown_service()


@pytest.fixture
def no_system_fonts(monkeypatch):
    """Point the font search at files that do not exist."""
    monkeypatch.setattr(
        share_card,
        "_FONT_CANDIDATES",
        (("/nonexistent/fonts/missing.ttf", 0), (r"Z:\nowhere\missing.ttc", 0)),
    )
    share_card.reset_font_cache()
    yield
    # Runs before monkeypatch restores the list, so the next lookup re-resolves it.
    share_card.reset_font_cache()


def _png(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def _assert_download(value: dict) -> Image.Image:
    payload = base64.b64decode(value["data"])
    assert len(payload) == value["bytes"]
    assert value["mime"] == "image/png"
    assert value["filename"].endswith(".png")
    assert "path" not in value
    image = _png(payload)
    assert image.format == "PNG"
    assert image.size == (share_card.CARD_W, share_card.CARD_H)
    assert (value["width"], value["height"]) == image.size
    return image


@pytest.mark.unit
def test_share_card_for_builtin_theme_is_a_browser_download(studio):
    result = theme_studio.run_entry_sync("export_share_card", {"theme_id": "amber-dusk"})
    assert result.ok, result.error
    _assert_download(result.value)
    assert result.value["kind"] == "png"
    assert not (studio.data_dir / "exports").exists()


@pytest.mark.unit
def test_share_card_for_current_theme_uses_its_name(studio):
    seeded = theme_studio.run_entry_sync("apply_saved_theme", {"id": "amber-dusk"})
    assert seeded.ok, seeded.error
    renamed = theme_studio.run_entry_sync("apply_theme", {"name": "樱花雾"})
    assert renamed.ok, renamed.error

    result = theme_studio.run_entry_sync("export_share_card", {})
    assert result.ok, result.error
    _assert_download(result.value)
    assert result.value["theme"] == "樱花雾"
    assert result.value["filename"] == "樱花雾.png"


@pytest.mark.unit
def test_share_card_rejects_non_string_name(studio):
    result = theme_studio.run_entry_sync("export_share_card", {"name": 123})
    assert not result.ok


@pytest.mark.unit
def test_share_card_unknown_theme_is_an_error(studio):
    result = theme_studio.run_entry_sync("export_share_card", {"theme_id": "no-such-theme"})
    assert not result.ok


@pytest.mark.unit
def test_share_card_renders_without_any_system_font(no_system_fonts):
    assert share_card._available_fonts() == ()
    for name in ("Aurora", "樱花雾 · 테마 · Тема ✨"):
        image = _png(
            share_card.render_share_card(
                name,
                {"--nts-accent": "#369", "--nts-chat-bg": "linear-gradient(#fff, rgba(0, 0, 0, .5))"},
                {},
                preset_label="Liquid",
                quality_label="High",
            )
        )
        assert image.size == (share_card.CARD_W, share_card.CARD_H)


@pytest.mark.unit
@pytest.mark.parametrize("locale", ["zh-CN", "ja", "ko", "ru", "en"])
def test_share_card_non_latin_text_does_not_crash(locale):
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    bundle = json.loads((root / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    labels = bundle["themeStudio"]["shareCard"]
    payload = share_card.render_share_card(
        "テーマ 테마 Тема 主題 ✨ \U0001f431",
        {},
        {"--nts-accent": "rgb(300, -4, 20)", "--nts-ai-bubble-text": "#eeeeeeaa"},
        labels=labels,
    )
    assert _png(payload).size == (share_card.CARD_W, share_card.CARD_H)


@pytest.mark.unit
def test_export_share_card_accepts_frontend_localized_labels(studio):
    result = theme_studio.run_entry_sync(
        "export_share_card",
        {
            "theme_id": "amber-dusk-material",
            "labels": {
                "title": "主题工坊",
                "base": "底色",
                "panel": "面板",
                "accent": "主色",
                "user": "用户",
                "assistant": "助手",
                "rim": "边缘光",
                "counts": "浅色 {{light}} · 深色 {{dark}}",
                "noMaterial": "无材质",
                "presets": {"frosted": "磨砂玻璃"},
                "qualities": {"high": "高质量"},
            },
        },
    )
    assert result.ok, result.error
    _assert_download(result.value)


@pytest.mark.unit
def test_download_filename_keeps_png_extension():
    name = ts_service.ThemeStudioService._download_filename("樱花雾" * 20 + ".png")
    assert name.endswith(".png")
    assert len(name) <= 40 + len(".png")


@pytest.mark.unit
def test_named_and_hsl_colours_are_used_instead_of_the_fallback():
    """Themes may keep CSS named colours or hsl(); the card must use them."""
    fallback = (1, 2, 3, 255)
    assert share_card._pick({"--nts-accent": "red"}, ("--nts-accent",), fallback) == (255, 0, 0, 255)
    green = share_card._pick({"--nts-accent": "hsl(120, 100%, 25%)"}, ("--nts-accent",), fallback)
    assert green[0] == 0 and green[2] == 0 and 120 <= green[1] <= 130
    assert share_card._pick({"--nts-accent": "#00f"}, ("--nts-accent",), fallback) == (0, 0, 255, 255)
    assert share_card._pick({"--nts-accent": "transparent"}, ("--nts-accent",), fallback) == fallback


@pytest.mark.unit
def test_light_theme_text_on_the_pale_card_switches_to_dark_ink():
    """A dark-only theme's white text must not be drawn on the pale card."""
    pale = (240, 244, 248, 255)
    white = (255, 255, 255, 255)
    ink = share_card._ink(white, pale)
    assert ink != white
    assert share_card.contrast(ink, pale) >= 7.0
    readable = (20, 30, 40, 255)
    assert share_card._ink(readable, pale) == readable
