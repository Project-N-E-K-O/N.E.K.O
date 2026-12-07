"""Pixel-level opacity contract for avatar-side panels across themes.

Daytime palettes (qingchuang) stack a daytime refract overlay on top of the sky
glass gradient, whereas dark palettes (xinghui, blackgold) set --nk-refract to
none and --nk-refract-opacity to 0. Both light and dark themes must render
completely opaque at default menuOpacity (factor = 1) and become symmetrically
translucent when the user lowers menuOpacity below 50% (factor < 1).
"""

from io import BytesIO
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image
import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]

PAGE_HTML = """<!doctype html>
<html>
<head>
<link rel="stylesheet" href="/static/css/neko-ui.css">
<link rel="stylesheet" href="/static/css/neko-avatar-menu.css">
<link rel="stylesheet" href="/static/css/social-hub.css">
<style>
  *, *::before, *::after { animation: none !important; transition: none !important; }
  html, body { width: 100%; height: 100%; margin: 0; padding: 0; }
  html.bg-mag, html.bg-mag body { background: #ff00ff !important; }
  html.bg-grn, html.bg-grn body { background: #00ff00 !important; }

  #live2d-popup-settings {
    position: fixed !important; left: 20px !important; top: 20px !important;
    width: 180px !important; height: 120px !important; display: flex !important;
  }
  #live2d-popup-mic {
    position: fixed !important; left: 220px !important; top: 20px !important;
    width: 180px !important; height: 120px !important; min-width: 180px !important; max-width: 180px !important;
    display: block !important;
  }
  [data-neko-sidepanel] {
    position: fixed !important; left: 420px !important; top: 20px !important;
    width: 180px !important; height: 120px !important; display: block !important;
  }
  .neko-social-hub-panel {
    position: fixed !important; left: 20px !important; top: 180px !important;
    width: 180px !important; height: 120px !important;
  }
  #orb-demo {
    position: fixed !important; left: 240px !important; top: 200px !important;
  }
</style>
</head>
<body>
  <div class="nk-orbs-host">
    <div id="live2d-popup-settings"></div>
    <div id="live2d-popup-mic"></div>
    <button id="orb-demo" class="nk-orb" type="button"><span class="nk-orb__face"></span></button>
  </div>
  <div data-neko-sidepanel="demo"></div>
  <div class="neko-social-hub-panel"></div>
</body>
</html>
"""

SURFACES = {
    "quick": "#live2d-popup-settings",
    "mic": "#live2d-popup-mic",
    "side": "[data-neko-sidepanel]",
    "hub": ".neko-social-hub-panel",
    "orb": "#orb-demo",
}


def _load_surface_harness(page: Page) -> None:
    def route(request_route):
        path = urlparse(request_route.request.url).path
        if path == "/":
            request_route.fulfill(content_type="text/html; charset=utf-8", body=PAGE_HTML)
            return
        asset = ROOT / path.lstrip("/")
        if asset.is_file():
            mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
            if mime.startswith("text/") or mime == "application/javascript":
                mime += "; charset=utf-8"
            request_route.fulfill(status=200, body=asset.read_bytes(), content_type=mime)
            return
        request_route.fulfill(status=404, body=b"")

    page.set_viewport_size({"width": 700, "height": 360})
    page.route("**/*", route)
    page.goto("http://neko.test/")


def _measure_surface_alphas(
    page: Page,
    *,
    theme: str | None,
    palette: str,
    factor: float,
) -> dict[str, float]:
    page.evaluate(
        """({ theme, palette, factor }) => {
            const root = document.documentElement;
            if (theme) root.setAttribute('data-theme', theme);
            else root.removeAttribute('data-theme');
            root.setAttribute('data-nk-palette', palette);
            root.style.setProperty('--neko-floating-menu-opacity-factor', String(factor));
        }""",
        {"theme": theme, "palette": palette, "factor": factor},
    )
    page.wait_for_timeout(50)

    page.evaluate("() => { const r = document.documentElement; r.classList.remove('bg-grn'); r.classList.add('bg-mag'); }")
    page.wait_for_timeout(30)
    img_mag = Image.open(BytesIO(page.screenshot(type="png"))).convert("RGB")

    page.evaluate("() => { const r = document.documentElement; r.classList.remove('bg-mag'); r.classList.add('bg-grn'); }")
    page.wait_for_timeout(30)
    img_grn = Image.open(BytesIO(page.screenshot(type="png"))).convert("RGB")

    # Difference between compositing over #ff00ff and #00ff00 equals (1 - alpha) * 255 per channel.
    alphas: dict[str, float] = {}
    for name, selector in SURFACES.items():
        box = page.locator(selector).bounding_box()
        assert box is not None, f"missing bounding box for {name}"
        cx = int(box["x"] + box["width"] / 2)
        cy = int(box["y"] + box["height"] / 2)
        rm, gm, bm = img_mag.getpixel((cx, cy))
        rg, gg, bg = img_grn.getpixel((cx, cy))
        bleed = ((rm - rg) + (gg - gm) + (bm - bg)) / (3.0 * 255.0)
        alphas[name] = 1.0 - bleed
    return alphas


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("theme", "palette"),
    [
        (None, "qingchuang"),
        ("dark", "xinghui"),
        ("dark", "blackgold"),
    ],
)
def test_avatar_menu_surfaces_are_opaque_by_default_and_translucent_when_lowered(
    page: Page,
    theme: str | None,
    palette: str,
) -> None:
    _load_surface_harness(page)

    default_alphas = _measure_surface_alphas(page, theme=theme, palette=palette, factor=1.0)
    for name, alpha in default_alphas.items():
        assert alpha >= 0.995, f"{palette}/{name} expected opaque at default factor=1, got alpha={alpha:.4f}"

    lowered_alphas = _measure_surface_alphas(page, theme=theme, palette=palette, factor=0.5)
    for name, alpha in lowered_alphas.items():
        assert 0.45 <= alpha <= 0.55, (
            f"{palette}/{name} expected ~0.50 alpha at factor=0.5, got alpha={alpha:.4f}"
        )
