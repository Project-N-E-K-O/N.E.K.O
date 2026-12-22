import base64
from io import BytesIO
from math import hypot
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from playwright.sync_api import Page

from tests.static_app_parts import add_migrated_domain_bundle


ROOT = Path(__file__).resolve().parents[2]
INDEX_CSS = ROOT / "static" / "css" / "index.css"
THEME_CSS = INDEX_CSS.with_name("neko-ui.css")
HAND_ASSET = ROOT / "static/assets/neko-idle/cat-grab-hand.png"
EXPRESSION_ASSET = ROOT / "static/assets/cat-resources/appearance/dev_neko/drag/cat-idle-cat-move-2.webp"


def _image_url(images: list[Image.Image], format: str, **options) -> str:
    buffer = BytesIO()
    images[0].save(buffer, format=format, append_images=images[1:], **options)
    return f"data:image/{format.lower()};base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _mount(page: Page, url: str, *, dwell: bool = False, wait_for_mask: bool = True) -> None:
    page.route(f"http://localhost/{HAND_ASSET.relative_to(ROOT).as_posix()}",
               lambda route: route.fulfill(path=str(HAND_ASSET)))
    page.route(f"http://localhost/{EXPRESSION_ASSET.relative_to(ROOT).as_posix()}",
               lambda route: route.fulfill(path=str(EXPRESSION_ASSET)))
    page.route("http://localhost/cat-input", lambda route: route.fulfill(
        status=200, content_type="text/html", body="<html></html>"
    ))
    page.goto("http://localhost/cat-input", timeout=5000)
    page.set_content(f"""
        <div id="under-cat" style="position: fixed; inset: 0; pointer-events: auto"></div>
        <div id="cat" class="neko-idle-return-button-container"
             data-neko-goodbye-idle-appearance="cat" data-neko-return-visible="true"
             style="position: fixed; pointer-events: auto; left: 100px; top: 100px">
          <div class="neko-idle-return-btn" style="width: 100px; height: 100px; pointer-events: auto">
            <img class="neko-idle-return-art" src="{url}">
            <div class="neko-idle-return-hit-area" aria-hidden="true"></div>
          </div>
        </div>
        <script>
          window.received = [];
          for (const id of ['cat', 'under-cat']) {{
            for (const event of ['pointerdown', 'click']) {{
              document.getElementById(id).addEventListener(event, () => window.received.push([id, event]));
            }}
          }}
        </script>
    """)
    css = "\n".join(line for line in INDEX_CSS.read_text(encoding="utf8").splitlines() if not line.startswith("@import "))
    page.add_style_tag(content=css)
    add_migrated_domain_bundle(page, "avatar-ui-buttons-home-extras")
    page.evaluate("""(dwell) => {
        const button = document.querySelector('.neko-idle-return-btn');
        const layer = button.querySelector('.neko-idle-return-hit-area');
        window.__NEKO_DESKTOP_RUNTIME__ = { catArtPointerDwell: dwell };
        window.NekoCatArtInput.attach(button, layer);
        window.catAt = (x, y) => !!document.elementFromPoint(x, y)?.closest('#cat');
        window.nativeCatAt = (x, y) => window.NekoCatArtInput.nativeRects(layer)
            .some(r => x >= r.x && y >= r.y && x < r.x + r.width && y < r.y + r.height);
    }""", dwell)
    if wait_for_mask:
        page.wait_for_function("document.querySelector('#cat[data-neko-cat-art-mask]')")
    if dwell:
        page.evaluate("() => window.NekoCatEdgeLift.prepare()")

@pytest.mark.parametrize("failure", ["unloaded", "no_decoder", "fetch"])
def test_cat_falls_back_to_the_return_button_without_a_current_mask(page: Page, failure: str) -> None:
    image = Image.new("RGBA", (20, 20))
    ImageDraw.Draw(image).rectangle((1, 2, 9, 17), fill="red")
    if failure == "no_decoder":
        page.add_init_script("window.ImageDecoder = undefined")
    if failure == "fetch":
        page.add_init_script("window.fetch = async () => new Response(null, {status: 503})")
    url = _image_url([image], "GIF")
    if failure == "unloaded":
        url = "http://localhost/unavailable-cat.gif"
        page.route(url, lambda route: route.abort())
    _mount(page, url, wait_for_mask=False)
    if failure != "unloaded":
        page.wait_for_function("document.querySelector('.neko-cat-art-frame canvas')?.style.visibility === 'hidden'")
    assert page.evaluate("""() => !document.querySelector('#cat[data-neko-cat-art-mask], .neko-cat-art-frame path[d]')
        && !window.NekoCatArtInput.hasMask(document.querySelector('.neko-idle-return-hit-area'))""")
    page.mouse.click(170, 150)
    assert page.evaluate("window.received") == [["cat", "pointerdown"], ["cat", "click"]]


def test_cat_collision_transform_moves_the_drawing_and_both_hit_regions(page: Page) -> None:
    image = Image.new("RGBA", (100, 100))
    ImageDraw.Draw(image).rectangle((20, 20, 40, 60), fill="red")
    _mount(page, _image_url([image], "PNG"))
    assert page.evaluate("[catAt(135, 140), nativeCatAt(135, 140)]") == [True, True]
    page.locator(".neko-idle-return-btn").evaluate("""button => {
        button.classList.add('is-neko-collision-deforming');
        button.style.setProperty('--neko-collision-shift-x', '30px');
        button.style.setProperty('--neko-collision-scale-x', '0.8');
        button.style.setProperty('--neko-collision-scale-y', '1.2');
    }""")
    page.wait_for_function("""() => {
        const frame = getComputedStyle(document.querySelector('.neko-cat-art-frame'));
        return frame.scale === '0.8 1.2' && frame.translate.startsWith('30px');
    }""")
    assert page.evaluate("[catAt(135, 140), nativeCatAt(135, 140), catAt(165, 140), nativeCatAt(165, 140)]") == [
        False, False, True, True,
    ]


def test_touch_keeps_bubbling_to_document_after_the_cat_sprite_changes(page: Page) -> None:
    before = Image.new("RGBA", (20, 20))
    after = Image.new("RGBA", (20, 20))
    ImageDraw.Draw(before).rectangle((1, 2, 9, 17), fill="red")
    ImageDraw.Draw(after).rectangle((10, 2, 18, 17), fill="blue")
    _mount(page, _image_url([before], "PNG"))
    page.evaluate("""url => {
        window.originalPath = document.querySelector('.neko-cat-art-frame path');
        window.touchesReceived = [];
        for (const name of ['touchstart', 'touchmove', 'touchend']) {
            document.addEventListener(name, event => {
                touchesReceived.push([name, event.target === originalPath]);
                if (name === 'touchmove') document.querySelector('.neko-idle-return-art').src = url;
                event.preventDefault();
            }, { passive: false });
        }
    }""", _image_url([after], "PNG"))
    session = page.context.new_cdp_session(page)
    session.send("Emulation.setTouchEmulationEnabled", {"enabled": True})
    session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 130, "y": 150}]})
    session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 148, "y": 150}]})
    page.wait_for_function("originalPath.closest('.neko-cat-art-frame')?.hidden && nativeCatAt(175, 150)")
    session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 175, "y": 150}]})
    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    assert page.evaluate("touchesReceived") == [
        ["touchstart", True], ["touchmove", True], ["touchmove", True], ["touchend", True],
    ]
    page.wait_for_function("!originalPath.isConnected")


def test_lift_hand_can_retry_after_a_loading_failure(page: Page) -> None:
    page.add_init_script("""(() => {
        const decode = HTMLImageElement.prototype.decode;
        window.handAttempts = 0;
        window.handClock = Date.now();
        Date.now = () => window.handClock;
        HTMLImageElement.prototype.decode = function () {
            if (this.src.endsWith('/cat-grab-hand.png') && ++handAttempts === 1) return Promise.reject(new Error('offline'));
            return decode.call(this);
        };
    })()""")
    image = Image.new("RGBA", (20, 20), "red")
    _mount(page, _image_url([image], "PNG"), dwell=True)
    assert page.evaluate("""async () => {
        await window.NekoCatEdgeLift.prepare();
        const duringBackoff = handAttempts;
        window.handClock += 1001;
        await window.NekoCatEdgeLift.prepare();
        await window.NekoCatEdgeLift.prepare();
        return [duringBackoff, handAttempts];
    }""") == [1, 2]


def test_cat_hit_testing_uses_alpha_and_follows_the_art_transform(page: Page) -> None:
    image = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((1, 2, 9, 17), fill="red")
    draw.rectangle((4, 6, 6, 13), fill=(0, 0, 0, 0))
    _mount(page, _image_url([image], "PNG"))

    page.mouse.click(125, 150)  # The hole inside the otherwise opaque silhouette.
    page.mouse.click(112, 150)  # An opaque area well outside the old central band.
    assert page.evaluate("window.received") == [
        ["under-cat", "pointerdown"], ["under-cat", "click"], ["cat", "pointerdown"], ["cat", "click"],
    ]
    assert page.evaluate("[nativeCatAt(125, 150), nativeCatAt(112, 150)]") == [False, True]

    page.locator(".neko-idle-return-art").evaluate("(art) => art.style.transform = 'scaleX(-1)'")
    page.wait_for_function("getComputedStyle(document.querySelector('.neko-cat-art-frame')).transform.startsWith('matrix(-1,')", timeout=5000)
    assert page.evaluate("[catAt(188, 150), nativeCatAt(188, 150)]") == [True, True]
    assert page.evaluate("[catAt(112, 150), nativeCatAt(112, 150)]") == [False, False]

    page.locator(".neko-idle-return-btn").evaluate("(button) => button.style.clipPath = 'polygon(0 0, 50% 0, 50% 100%, 0 100%)'")
    assert page.evaluate("[catAt(188, 150), nativeCatAt(188, 150)]") == [False, False]


@pytest.mark.parametrize(("edge", "angle", "left", "top"), [
    ("top", 180, 150, -40),
    ("left", 60, -40, 100),
    ("right", -60, 340, 100),
    ("top-left", 120, -40, -40),
])
def test_edge_lift_draws_the_grip_and_cat_in_the_same_frame(
    page: Page, edge: str, angle: int, left: int, top: int,
) -> None:
    image = Image.new("RGBA", (100, 100))
    draw = ImageDraw.Draw(image)
    draw.ellipse((16, 20, 84, 56), fill="red")
    draw.ellipse((23, 50, 77, 95), fill="red")
    page.set_viewport_size({"width": 400, "height": 280})
    _mount(page, _image_url([image], "PNG"), dwell=True)
    if edge == "left":
        page.evaluate("localStorage.setItem('nekoCatLiftStyle', 'nape-outline')")
    page.evaluate("""async ({edge, left, top}) => {
        const container = document.querySelector('#cat');
        const button = container.querySelector('.neko-idle-return-btn');
        const layer = button.querySelector('.neko-idle-return-hit-area');
        const controller = window.NekoEdgePeekController;
        const art = button.querySelector('.neko-idle-return-art');
        const edgeClass = 'is-cat1-edge-peek-' + edge;
        const realNow = performance.now.bind(performance);
        let now = realNow();
        performance.now = () => now;
        window.edgePeekLockEnabled = false;
        Object.assign(container.style, {left: left + 'px', top: top + 'px'});
        button.classList.add(edgeClass);
        controller.begin({button, container, mode: 'drag-edge', phase: 'peeking', edge});
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        // Match the transition installed on the actual desktop return button.
        art.style.transition = 'transform 180ms ease, filter 180ms ease, opacity 180ms ease';
        const regions = window.NekoCatArtInput.nativeRects(layer);
        const hit = {x: regions[0].x + 0.5, y: regions[0].y + 0.5};
        const blank = {x: 110, y: 12};
        const sample = (point, time, details) => {
            now = time;
            window.NekoCatArtInput.sampleDesktopPointer({...point, ...details});
        };
        const entered = now + 2100;

        // A stationary cursor and a held game button both leave the cat attached.
        for (let t = 0; t <= 600; t += 100) sample(hit, entered + t);
        for (let t = 700; t <= 1400; t += 100) sample(hit, entered + t, {mouseButtonDown: true});
        if (window.NekoCatArtInput.nativeRects(layer).length || container.querySelector('.neko-cat-edge-lift')) {
            throw new Error('Idle or pressed cursor could arm a lift');
        }

        window.paintFrames = [];
        window.reachFrames = [];
        window.landedAngles = [];
        const handoff = new MutationObserver(() => {
            if (container.hasAttribute('data-neko-cat-lifting')) return;
            handoff.disconnect();
            const record = () => {
                const surface = layer.querySelector('.neko-cat-art-frame');
                const matrix = new DOMMatrix(getComputedStyle(surface).transform);
                landedAngles.push(Math.atan2(-matrix.c, matrix.d) * 180 / Math.PI);
                if (landedAngles.length < 16) requestAnimationFrame(record);
            };
            record();
        });
        handoff.observe(container, {attributes: true, attributeFilter: ['data-neko-cat-lifting']});
        const draw = CanvasRenderingContext2D.prototype.drawImage;
        const clear = CanvasRenderingContext2D.prototype.clearRect;
        const fill = CanvasRenderingContext2D.prototype.fill;
        const stroke = CanvasRenderingContext2D.prototype.stroke;
        const sleeveCanvases = new WeakSet();
        const blends = new WeakMap();
        window.expressionFrames = new Set();
        let scene, handDraw;
        CanvasRenderingContext2D.prototype.clearRect = function (...args) {
            if (this.canvas.classList.contains('neko-cat-edge-lift')) {
                scene = this.getTransform();
                handDraw = null;
            }
            return clear.apply(this, args);
        };
        CanvasRenderingContext2D.prototype.fill = function (...args) {
            if (this.fillStyle instanceof CanvasGradient) sleeveCanvases.add(this.canvas);
            return fill.apply(this, args);
        };
        CanvasRenderingContext2D.prototype.stroke = function (...args) {
            if (this.strokeStyle instanceof CanvasGradient) sleeveCanvases.add(this.canvas);
            return stroke.apply(this, args);
        };
        CanvasRenderingContext2D.prototype.drawImage = function (source, ...args) {
            if (this.globalCompositeOperation === 'lighter') blends.set(this.canvas, this.globalAlpha);
            if (this.canvas.classList.contains('neko-cat-edge-lift')) {
                const matrix = this.getTransform();
                if (source instanceof HTMLCanvasElement) {
                    if (source.width === 256) expressionFrames.add(source);
                    const crown = matrix.transformPoint(new DOMPoint(50 + args[0], 22 + args[1]));
                    const handMatrix = handDraw.matrix;
                    paintFrames.push({
                        time: performance.now(),
                        angle: Math.atan2(matrix.b, matrix.a) * 180 / Math.PI,
                        shared: handDraw.canvas === this.canvas,
                        x: crown.x, y: crown.y, gripY: -args[1],
                        gripError: Math.hypot(handMatrix.e - matrix.e, handMatrix.f - matrix.f),
                        handX: (handMatrix.e - scene.e) / scene.a, handY: (handMatrix.f - scene.f) / scene.d,
                        closed: handDraw.closed, sleeve: sleeveCanvases.has(this.canvas),
                        expression: source.width === 256 ? 1 : blends.get(source) || 0,
                    });
                } else {
                    if (handDraw) throw new Error('The hand must be drawn only once, behind the cat');
                    handDraw = {canvas: this.canvas, matrix, closed: args[0] > 0};
                    if (!container.hasAttribute('data-neko-cat-lifting')) {
                        reachFrames.push({
                            handX: (matrix.e - scene.e) / scene.a, handY: (matrix.f - scene.f) / scene.d,
                        });
                    }
                }
            }
            return draw.call(this, source, ...args);
        };

        const nextFrames = (count) => new Promise(resolve => {
            const next = () => --count ? requestAnimationFrame(next) : resolve();
            requestAnimationFrame(next);
        });
        const distanceFromEntry = () => {
            const start = reachFrames[0];
            const current = reachFrames.at(-1);
            return Math.hypot(current.handX - start.handX, current.handY - start.handY);
        };
        const stillPeeking = () => !container.hasAttribute('data-neko-cat-lifting')
            && window.NekoCatArtInput.nativeRects(layer).length === 0
            && getComputedStyle(button).opacity === '1';
        sample(blank, entered + 1500);
        sample(hit, entered + 1550);
        const reaching = container.querySelector('.neko-cat-edge-lift');
        if (!reaching || !stillPeeking()) throw new Error('Hover should show a hand while keeping the cat attached');
        const handBehindCat = () => {
            const handLayer = Number(getComputedStyle(reaching).zIndex) || 0;
            const catLayer = Number(getComputedStyle(button).zIndex) || 0;
            return handLayer < catLayer || (handLayer === catLayer
                && Boolean(reaching.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING));
        };
        if (!handBehindCat()) throw new Error('The approaching hand should stay behind the cat');
        await new Promise(resolve => setTimeout(resolve, 110));
        sample(hit, entered + 1650);
        const extension = distanceFromEntry();
        if (extension <= 0) throw new Error('The hand should move before the dwell completes');
        if (['left', 'right', 'top'].includes(edge)) {
            const pixels = reaching.getContext('2d').getImageData(0, 0, reaching.width, reaching.height).data;
            if (!pixels.some((alpha, i) => i % 4 === 3 && alpha > 128)) {
                throw new Error('The hand should already be visible while approaching');
            }
        }
        sample(blank, entered + 1700);
        await nextFrames(4);
        if (!stillPeeking() || distanceFromEntry() >= extension) throw new Error('Leaving early should retract the hand');
        if (!handBehindCat()) throw new Error('The retracting hand should stay behind the cat');

        sample(hit, entered + 1800);
        if (container.querySelector('.neko-cat-edge-lift') !== reaching) throw new Error('Re-entering should reuse the retracting hand');
        for (let t = 1900; t <= 2200; t += 100) sample(hit, entered + t);
        sample(hit, entered + 2299);
        if (!stillPeeking()) throw new Error('The hand should stay open just before the dwell deadline');
        sample(hit, entered + 2300);
        if (edge === 'top') {
            const border = reaching.getContext('2d').getImageData(0, 0, reaching.width, 1).data;
            if (!border.some((alpha, i) => i % 4 === 3 && alpha > 200
                && border[i - 2] - border[i - 3] > 15 && border[i - 1] - border[i - 2] > 15)) {
                throw new Error('The top sleeve must reach the screen border while grabbing');
            }
        }
        performance.now = realNow;
        if (!container.hasAttribute('data-neko-cat-lifting') || window.NekoCatArtInput.nativeRects(layer).length) {
            throw new Error('Canvas should own the visual while the cat is transparent to the pointer');
        }
    }""", {"edge": edge, "left": left, "top": top})
    assert page.locator(".neko-idle-return-btn").evaluate("(el) => getComputedStyle(el).opacity") == "0"
    assert page.locator(".neko-cat-edge-lift").evaluate("(el) => getComputedStyle(el).zIndex") == "4"
    page.wait_for_function("!document.querySelector('.neko-cat-edge-lift')")
    frames = page.evaluate("paintFrames")
    reach = page.evaluate("reachFrames")
    entry = reach[0]
    assert abs(frames[0]["angle"]) == pytest.approx(abs(angle), abs=0.1)
    start, end = frames[0], frames[-1]
    assert hypot(end["x"] - start["x"], end["y"] - start["y"]) <= 23
    assert all(frame["shared"] and frame["sleeve"] for frame in frames)
    assert 13 < start["gripY"] < 34
    if edge == "left":
        assert entry["handX"] < 0
    elif edge == "right":
        assert entry["handX"] > 400
    elif edge == "top":
        assert entry["handY"] < 0
        assert any(frame["handY"] > 0 for frame in reach)
        retreat = [frame["handY"] for frame in frames if not frame["closed"]]
        assert retreat == sorted(retreat, reverse=True)
    else:
        assert entry["handX"] < 0 or entry["handY"] < 0
    assert end["handX"] == pytest.approx(entry["handX"], abs=0.01)
    assert end["handY"] == pytest.approx(entry["handY"], abs=0.01)
    held = [frame for frame in frames if frame["closed"]]
    assert start["expression"] == end["expression"] == 0
    assert any(0 < frame["expression"] < 1 for frame in held)
    assert any(frame["expression"] == 1 for frame in held)
    assert page.evaluate("expressionFrames.size") == 1
    assert held[-1]["time"] - held[0]["time"] < 1400
    assert any(0 < frame["expression"] < 1 and not frame["closed"] for frame in frames)
    turns = [frame for frame in held if 2 < abs(frame["angle"]) < abs(angle) - 2]
    assert len(turns) >= 3
    assert all(abs(first["angle"]) >= abs(second["angle"]) - 0.1 for first, second in zip(turns, turns[1:]))
    assert all(frame["gripError"] < 1 for frame in held)
    assert held[-1]["angle"] == pytest.approx(0, abs=0.1)
    page.wait_for_function("landedAngles.length === 16")
    assert page.evaluate("landedAngles") == pytest.approx([0] * 16, abs=0.1)
    assert page.evaluate("""() => {
        const cat = document.querySelector('#cat');
        const button = cat.querySelector('.neko-idle-return-btn');
        const {left, top} = cat.getBoundingClientRect();
        return !window.NekoEdgePeekController.isActive(button)
            && getComputedStyle(button).opacity === '1'
            && catAt(left + 50, top + 45) && nativeCatAt(left + 50, top + 45);
    }""")


@pytest.mark.parametrize(("mode", "edge", "visual_class"), [
    ("desktop-window", "left", "is-cat1-desktop-window-edge-peek-left"),
    ("top-edge", "top", "is-cat1-desktop-window-top-edge-active"),
    ("live2d-edge-peek", "top-left", None),
])
def test_window_edge_or_live2d_anchor_accepts_a_cat_press_without_hover(
    page: Page, mode: str, edge: str, visual_class: str | None,
) -> None:
    image = Image.new("RGBA", (100, 100))
    ImageDraw.Draw(image).rectangle((20, 20, 80, 80), fill="red")
    _mount(page, _image_url([image], "PNG"), dwell=True)
    point = page.evaluate("""async ({mode, edge, visualClass}) => {
        const container = document.querySelector('#cat');
        const button = container.querySelector('.neko-idle-return-btn');
        const layer = button.querySelector('.neko-idle-return-hit-area');
        const input = window.NekoCatArtInput;
        const controller = window.NekoEdgePeekController;
        const center = () => {
            const rect = input.nativeRects(layer).sort((a, b) => b.width - a.width)[0];
            return {x: rect.x + rect.width / 2, y: rect.y + rect.height / 2};
        };
        const realNow = performance.now;
        let now = realNow.call(performance);
        performance.now = () => now;
        try {
            window.edgePeekLockEnabled = true;
            controller.begin({button, container, mode: 'drag-edge', phase: 'peeking', edge: 'left'});
            const screenPoint = center();
            now += 2100;
            input.sampleDesktopPointer({x: 1, y: 1});
            now += 50;
            input.sampleDesktopPointer(screenPoint);
            if (!container.querySelector('.neko-cat-edge-lift')) throw new Error('Expected the screen hover hand');

            if (mode === 'live2d-edge-peek') {
                container.setAttribute('data-neko-live2d-peek-anchor', edge);
                controller.begin({button, container, mode, phase: 'peeking', edge});
            } else {
                button.classList.add(visualClass);
                controller.begin({button, container, mode, phase: 'walking', edge});
                controller.setPhase(button, 'peeking');
            }
            controller.applyLock(button, true);
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            const point = center();
            const canDrag = () => !controller.shouldBlockReturnBallDrag(button, container)
                && window.catAt(point.x, point.y) && window.nativeCatAt(point.x, point.y)
                && input.allowsPointerInput(layer);
            if (!canDrag()) throw new Error(mode + ' should allow direct drag');
            now += 2100;
            input.sampleDesktopPointer({x: 1, y: 1});
            if (!canDrag()) throw new Error(mode + ' should still allow direct drag after the grace period');
            for (let i = 0; i < 7; i++) {
                now += 100;
                input.sampleDesktopPointer(point);
                if (container.querySelector('.neko-cat-edge-lift')) throw new Error(mode + ' should not show the hover hand');
            }
            return point;
        } finally {
            performance.now = realNow;
        }
    }""", {"mode": mode, "edge": edge, "visualClass": visual_class})
    page.mouse.click(point["x"], point["y"])
    assert page.evaluate("window.received") == [["cat", "pointerdown"], ["cat", "click"]]


def test_freshly_docked_cat_can_be_grabbed_again_before_hover_is_required(page: Page) -> None:
    image = Image.new("RGBA", (20, 20))
    ImageDraw.Draw(image).rectangle((1, 2, 8, 17), fill="red")
    _mount(page, _image_url([image], "PNG"), dwell=True)
    page.evaluate("""() => {
        let now = 0;
        const container = document.querySelector('#cat');
        const button = container.querySelector('.neko-idle-return-btn');
        const controller = window.NekoEdgePeekController;
        performance.now = () => now;
        window.edgePeekLockEnabled = true;
        controller.begin({button, container, mode: 'drag-edge', phase: 'peeking', edge: 'left'});
        window.dragBlocked = () => controller.shouldBlockReturnBallDrag(button, container);
        window.sample = (x, time) => {
            now = time;
            window.NekoCatArtInput.sampleDesktopPointer({x, y: 150});
        };
    }""")

    assert page.evaluate("[catAt(112, 150), nativeCatAt(112, 150), dragBlocked()]") == [True, True, False]
    assert page.evaluate("[catAt(165, 150), nativeCatAt(165, 150)]") == [False, False]
    page.mouse.move(112, 150)
    page.mouse.down()
    assert page.evaluate("window.received[0]") == ["cat", "pointerdown"]
    page.mouse.up()
    assert page.locator(".neko-cat-edge-lift").count() == 0

    page.evaluate("sample(112, 1999)")
    assert page.evaluate("[catAt(112, 150), nativeCatAt(112, 150), dragBlocked()]") == [True, True, False]
    page.evaluate("sample(112, 2000)")
    assert page.evaluate("[catAt(112, 150), nativeCatAt(112, 150), dragBlocked()]") == [False, False, True]


@pytest.mark.parametrize("replacement", ["cached", "loading", "failure", "transparent", "wide"])
def test_screen_edge_hover_tracks_cat_art_replacement(page: Page, replacement: str) -> None:
    before = Image.new("RGBA", (100, 100))
    after = Image.new("RGBA", (160 if replacement == "wide" else 100, 100))
    ImageDraw.Draw(before).rectangle((10, 10, 60, 80), fill="red")
    left = 45 if replacement == "transparent" else 15
    ImageDraw.Draw(after).rectangle((left, 10, 80, 80), fill="blue")
    page.clock.install()
    _mount(page, _image_url([before], "PNG"), dwell=True)
    after_url = _image_url([after], "PNG")
    delayed = replacement in ("loading", "failure")
    pending = []
    if delayed:
        _, encoded = after_url.split(",", 1)
        png = base64.b64decode(encoded)
        after_url = "http://localhost/replacement-cat.png"
        page.route(after_url, lambda route: pending.append(route))
    else:
        page.evaluate("""async url => {
            const image = new Image();
            image.src = url;
            await image.decode();
        }""", after_url)

    page.clock.pause_at(page.evaluate("Date.now() + 100"))
    page.evaluate("""() => {
        const container = document.querySelector('#cat');
        const button = container.querySelector('.neko-idle-return-btn');
        const layer = button.querySelector('.neko-idle-return-hit-area');
        const input = window.NekoCatArtInput;
        window.NekoEdgePeekController.begin({button, container, mode: 'drag-edge', phase: 'peeking', edge: 'left'});
        window.sampleCat = (x = 130) => input.sampleDesktopPointer({x, y: 150});
        window.catIsPassingInputThrough = () => !catAt(130, 150) && !nativeCatAt(130, 150)
            && !input.allowsPointerInput(layer);
        window.catIsLifting = () => container.hasAttribute('data-neko-cat-lifting');
    }""")
    page.clock.run_for(2100)
    page.evaluate("sampleCat(1); sampleCat(); window.approachingHand = document.querySelector('.neko-cat-edge-lift')")
    assert page.evaluate("!!approachingHand && catIsPassingInputThrough()")
    page.clock.run_for(125)
    page.evaluate("sampleCat()")
    art = page.locator(".neko-idle-return-art")
    if delayed:
        with page.expect_request(after_url):
            art.evaluate("(art, url) => { art.src = url; }", after_url)
        page.clock.run_for(75)
        assert art.evaluate("art => !art.complete")
        assert page.evaluate("catIsPassingInputThrough()")
        page.evaluate("sampleCat()")
        if replacement == "failure":
            pending[0].abort()
            art.evaluate("art => art.decode().catch(() => {})")
            page.clock.run_for(200)
            assert page.evaluate("catAt(130, 150) && !approachingHand.isConnected && !catIsLifting()")
            return
        pending[0].fulfill(content_type="image/png", body=png)
        page.route(after_url, lambda route: route.fulfill(content_type="image/png", body=png))
    else:
        art.evaluate("(art, url) => { art.src = url; }", after_url)
        page.clock.run_for(75)
    art.evaluate("art => art.decode()")
    page.clock.run_for(50)
    assert page.evaluate("approachingHand.isConnected && catIsPassingInputThrough()")
    page.evaluate("sampleCat()")
    page.clock.run_for(125)
    page.evaluate("sampleCat()")
    page.clock.run_for(124)
    page.evaluate("sampleCat()")
    assert page.evaluate("!catIsLifting() && catIsPassingInputThrough()")
    if replacement == "wide":
        page.evaluate("""() => {
            const drawImage = CanvasRenderingContext2D.prototype.drawImage;
            CanvasRenderingContext2D.prototype.drawImage = function (source, ...args) {
                if (source.matches?.('.neko-cat-art-frame > canvas') && args.length === 4) {
                    window.grabbedAspectRatio = args[2] / args[3];
                }
                return drawImage.call(this, source, ...args);
            };
        }""")
    page.clock.run_for(1)
    page.evaluate("sampleCat()")
    assert page.evaluate("catIsLifting() && approachingHand.isConnected") is (replacement != "transparent")
    if replacement == "wide":
        assert page.evaluate("grabbedAspectRatio") == pytest.approx(1.6)


@pytest.mark.parametrize("keep_current_src", [True, False])
def test_old_sprite_decoder_failure_restores_clicks_while_new_sprite_is_loading(
    page: Page, keep_current_src: bool
) -> None:
    before = Image.new("RGBA", (100, 100))
    ImageDraw.Draw(before).rectangle((10, 10, 60, 80), fill="red")
    png = BytesIO()
    before.save(png, format="PNG")
    before_url = "http://localhost/previous-cat.png"
    page.route(before_url, lambda route: route.fulfill(content_type="image/png", body=png.getvalue()))
    page.add_init_script("""(() => {
        const fetchImage = window.fetch.bind(window);
        window.fetch = (url, options) => url === 'http://localhost/previous-cat.png'
            ? new Promise(resolve => { window.failOldSprite = () => resolve(new Response(null, {status: 503})); })
            : fetchImage(url, options);
    })()""")
    _mount(page, before_url)
    assert not page.evaluate("catAt(180, 150)")
    after_url = "http://localhost/next-cat.png"
    pending = []
    page.route(after_url, lambda route: pending.append(route))
    art = page.locator(".neko-idle-return-art")
    with page.expect_request(after_url):
        art.evaluate("""(art, [url, keep]) => {
            // Some browsers clear currentSrc before the replacement is ready.
            const previous = keep ? art.currentSrc : '';
            const currentSrc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'currentSrc').get;
            Object.defineProperty(art, 'currentSrc', {get: () => art.complete ? currentSrc.call(art) : previous});
            art.src = url;
        }""", [after_url, keep_current_src])
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    assert art.evaluate("art => [art.complete, art.currentSrc]") == [False, before_url if keep_current_src else ""]
    assert page.evaluate("catAt(130, 150) && nativeCatAt(130, 150)")
    assert page.evaluate("!catAt(180, 150) && !nativeCatAt(180, 150)")
    page.evaluate("failOldSprite()")
    page.wait_for_function("document.querySelector('.neko-cat-art-frame canvas')?.style.visibility === 'hidden'")
    assert page.evaluate("catAt(180, 150) && !document.querySelector('#cat[data-neko-cat-art-mask]')")
    pending[0].abort()


@pytest.mark.parametrize("format", ["GIF", "WEBP"])
def test_animation_hit_area_comes_from_the_frame_being_drawn(page: Page, format: str) -> None:
    left = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
    right = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
    ImageDraw.Draw(left).rectangle((1, 1, 8, 18), fill="red")
    ImageDraw.Draw(right).rectangle((11, 1, 18, 18), fill="red")
    _mount(page, _image_url([left, right], format, save_all=True, duration=300, loop=0, disposal=2))
    for x, other_x, source_x in [(120, 180, 4), (180, 120, 16)]:
        page.wait_for_function("""({ x, otherX, sourceX }) => {
            const canvas = document.querySelector('.neko-cat-art-frame canvas');
            return canvas.getContext('2d').getImageData(sourceX, 10, 1, 1).data[3] > 0
                && catAt(x, 150) && nativeCatAt(x, 150) && !catAt(otherX, 150) && !nativeCatAt(otherX, 150);
        }""", arg={"x": x, "otherX": other_x, "sourceX": source_x})
