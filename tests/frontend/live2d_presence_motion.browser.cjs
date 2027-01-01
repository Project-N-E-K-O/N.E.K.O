'use strict';
// Run separately with node tests/frontend/live2d_presence_motion.browser.cjs.
// Every URL is fulfilled from the checkout. No backend or microphone is used.
const path = require('node:path');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const root = path.resolve(__dirname, '../..');
const scripts = [
    'libs/live2dcubismcore.min.js', 'libs/live2d.min.js', 'libs/pixi.min.js', 'libs/index.min.js',
    'avatar/avatar-touch-gestures.js', 'live2d/live2d-core.js',
    'live2d/live2d-interaction.js', 'live2d/live2d-presence-motion.js'
];
const html = '<!doctype html><style>*{margin:0}body{background:#f6fbfe}canvas{touch-action:none}</style>' +
    '<div id="live2d-container"><canvas id="live2d-canvas"></canvas></div>' +
    scripts.map(name => '<script src="/static/' + name + '"></script>').join('');

async function run() {
    const browser = await chromium.launch({
        channel: 'chromium', headless: true,
        args: ['--enable-webgl', '--ignore-gpu-blocklist', '--enable-unsafe-swiftshader']
    });
    try {
        const page = await browser.newPage({ offline: true, hasTouch: true, viewport: { width: 1040, height: 700 } });
        const errors = [];
        page.on('pageerror', err => errors.push(err.message));
        await page.route('**/*', route => {
            const url = new URL(route.request().url());
            if (url.origin === 'http://localhost') {
                if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
                if (url.pathname.startsWith('/static/mao_pro/') || scripts.includes(url.pathname.slice(8))) {
                    const filename = path.join(root, url.pathname);
                    if (fs.existsSync(filename)) return route.fulfill({ path: filename });
                }
            }
            errors.push('Unexpected request: ' + url.pathname);
            return route.abort();
        });
        await page.goto('http://localhost/');
        const details = await page.evaluate(async () => {
            const view = document.getElementById('live2d-canvas');
            const app = new PIXI.Application({ view, width: 1040, height: 700, resolution: 1.5, autoDensity: true,
                preserveDrawingBuffer: true, antialias: true, backgroundAlpha: 0, autoStart: false });
            const model = await PIXI.live2d.Live2DModel.from('/static/mao_pro/mao_pro.model3.json', {
                autoInteract: false, autoUpdate: false
            });
            const manager = window.live2dManager = new Live2DManager();
            manager.currentModel = model;
            manager._isModelReadyForInteraction = true;
            manager.pixi_app = app;
            app.stage.addChild(model);
            const im = model.internalModel;
            // Mao ships unnamed hit areas. Mirror the loader in live2d-model.js.
            delete im.hitAreas[''];
            for (const { Id: id } of im.settings.hitAreas) {
                im.hitAreas[id] = { id, name: id, index: im.coreModel.getDrawableIndex(id) };
            }
            model.anchor.set(.5, 0);
            model.position.set(540, 5);
            model.scale.set(650 / im.originalHeight);
            const saved = () => [model.x, model.y, model.scale.x, model.scale.y, model.rotation];
            const capture = () => {
                app.renderer.render(app.stage);
                const gl = app.renderer.gl, w = gl.drawingBufferWidth, h = gl.drawingBufferHeight;
                const data = new Uint8Array(w * h * 4);
                gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, data);
                let left = w, top = h, right = 0, total = 0;
                for (let n = 3; n < data.length; n += 4) {
                    if (data[n] < 30) continue;
                    const x = (n >> 2) % w, y = h - 1 - Math.floor(n / (w * 4));
                    if (y > .52 * h) continue;
                    left = Math.min(left, x); right = Math.max(right, x);
                    top = Math.min(top, y);
                    total++;
                }
                const regions = manager.getModelInputRegionRects({ padding: 0 });
                return { left: left / 1.5, top: top / 1.5, width: (right - left) / 1.5,
                    area: total, regionTop: Math.min(...regions.map(r => r.top)), saved: saved() };
            };
            const cancels = [];
            const motion = NekoLive2DPresenceMotion.create(manager, { onCancel: reason => cancels.push(reason) });
            const results = [];
            const renderTexture = PIXI.RenderTexture.create({ width: 1040, height: 700 });
            function offscreen() {
                app.renderer.render(model, { renderTexture, clear: true });
                const data = app.renderer.extract.pixels(renderTexture);
                return data.reduce((count, byte, i) => count + (i % 4 === 3 && byte > 30 ? 1 : 0), 0);
            }
            for (const dir of [1, -1]) {
                model.scale.x = Math.abs(model.scale.x) * dir;
                model.update(16.667);
                const base = capture();
                const texture = offscreen();
                const accepted = motion.apply({ near: 1 });
                const close = capture();
                const during = offscreen();
                motion.apply({ side: 1 });
                const moved = capture();
                motion.reset();
                const restored = capture();
                results.push({ dir, base, accepted, close, moved, restored, texture, during });
            }
            renderTexture.destroy(true);
            model.scale.x = Math.abs(model.scale.x);
            const initial = capture();
            const controls = document.createElement('div');
            controls.id = 'live2d-floating-buttons';
            const face = manager.getHeadScreenRectInfo().rect;
            Object.assign(controls.style, {
                position: 'absolute', width: '44px', top: '0px', height: '630px',
                left: (face.right + 51) + 'px', opacity: '1'
            });
            document.body.append(controls);
            motion.apply({ side: 1 });
            const toolbarTravel = capture().left - initial.left;
            motion.reset();
            controls.style.opacity = '0';
            motion.apply({ side: 1 });
            const hiddenTravel = capture().left - initial.left;
            motion.reset();
            controls.remove();
            capture();
            // Exercise the shipped zoom, drag and hit code without writing settings.
            manager._debouncedSnapCheck = () => {};
            manager._settleLive2DDragTerminal = async () => {};
            manager.setupWheelZoom(model);
            manager.setupDragAndDrop(model);
            manager.setupTouchZoom(model);
            const cell = x => ({ customArea: { rect: { x, y: .22, width: .13, height: .16 } } });
            manager._getCurrentTouchSetConfig = () => ({ center: cell(.48), right: cell(.73) });
            const responses = [];
            manager._playTouchSetWithFallback = async id => responses.push(id);
            window.testMotion = { model, motion, cancels, capture, saved, responses };
            const hit = x => model.hitTest(x, 201).length > 0;
            const dragHits = () => [381, 814].map(x => model.containsPoint({ x, y: 201 }));
            const initialHits = [hit(486), hit(672)];
            const initialDrag = dragHits();
            motion.apply({ side: 1 });
            capture();
            return { results, cancels, toolbarTravel, hiddenTravel, initialHits, shiftedHits: [hit(486), hit(672)],
                initialDrag, shiftedDrag: dragHits(), nativeArea: model.hitTest(672, 201)[0], original: saved() };
        });
        console.log(JSON.stringify(details));
        assert.deepEqual(errors, []);
        assert.deepEqual(details.cancels, []);
        for (const { base, close, moved, accepted, restored, texture, during } of details.results) {
            assert(accepted);
            assert(base.area > 100 && close.area > base.area * 1.04 && close.top >= 1);
            assert(moved.left > base.left + 10);
            assert.deepEqual(close.saved, base.saved);
            assert.deepEqual(moved.saved, base.saved);
            assert.deepEqual(restored, base);
            assert.equal(during, texture);
        }
        assert.deepEqual(details.initialHits, [true, false]);
        assert(Math.abs(details.toolbarTravel - 39) < 1);
        assert(details.hiddenTravel > details.toolbarTravel + 30);
        assert.deepEqual(details.shiftedHits, [false, true]);
        assert.deepEqual(details.initialDrag, [true, false]);
        assert.deepEqual(details.shiftedDrag, [false, true]);
        assert.equal(details.nativeArea, 'HitAreaBody');
        await page.mouse.click(672, 201, { delay: 35 });
        await page.waitForFunction(() => testMotion.responses.length > 0, null, { timeout: 3000 });
        const custom = await page.evaluate(() => {
            const { motion, capture, responses } = testMotion;
            const manager = window.live2dManager;
            const picked = [manager._lastPointerDownCustomTouchAreaId, responses[0]];
            manager._getCurrentTouchSetConfig = () => null;
            manager._lastTouchSetTriggerAt = 0;
            motion.reset();
            motion.apply({ side: 1 });
            capture();
            return picked;
        });
        assert.deepEqual(custom, ['center', 'center']);
        await page.touchscreen.tap(672, 201);
        await page.waitForFunction(() => testMotion.responses.length > 1, null, { timeout: 3000 });
        const touch = await page.evaluate(() => {
            const { motion, capture, responses, cancels } = testMotion;
            motion.reset();
            motion.apply({ side: 1 });
            capture();
            return { responses, cancels: cancels.splice(0) };
        });
        assert.deepEqual(touch.responses, ['center', details.nativeArea]);
        assert.deepEqual(touch.cancels, ['pointerdown', 'pointerdown']);
        await page.mouse.move(381, 201);
        await page.mouse.down();
        await page.mouse.move(414, 216, { steps: 3 });
        await page.mouse.up();
        const emptyDrag = await page.evaluate(() => {
            const { motion, capture, cancels, saved } = testMotion;
            motion.reset();
            motion.apply({ side: 1 });
            capture();
            return { saved: saved(), cancels: cancels.splice(0) };
        });
        assert.deepEqual(emptyDrag, { saved: details.original, cancels: ['pointerdown'] });
        // The old silhouette must pass a wheel through, and the new one must
        // still accept it, even though the motion releases in event capture.
        await page.mouse.move(486, 201);
        await page.mouse.wheel(0, -100);
        await page.waitForFunction(() => testMotion.cancels.length > 0, null, { timeout: 3000 });
        const missed = await page.evaluate(() => {
            const { motion, capture, saved } = testMotion;
            motion.reset();
            motion.apply({ side: 1 });
            capture();
            return saved();
        });
        assert.deepEqual(missed, details.original);
        await page.mouse.move(672, 201);
        await page.mouse.wheel(0, -100);
        await page.waitForFunction(() => testMotion.cancels.length > 1, null, { timeout: 3000 });
        const afterZoom = await page.evaluate(() => {
            const { saved, motion, capture } = testMotion;
            motion.reset();
            motion.apply({ near: .8, side: 1 });
            capture();
            return saved();
        });
        assert(afterZoom[2] > details.original[2]);
        await page.mouse.move(814, 201);
        await page.mouse.down();
        await page.mouse.move(874, 223, { steps: 4 });
        await page.mouse.up();
        const final = await page.evaluate(() => {
            const { cancels, motion, saved } = testMotion;
            const rearmed = motion.apply({ side: 1 });
            motion.destroy();
            return { cancels, rearmed, saved: saved() };
        });
        console.log(JSON.stringify(final));
        assert.deepEqual(final.cancels, ['wheel', 'wheel', 'pointerdown']);
        assert.equal(final.rearmed, false);
        assert(Math.abs(final.saved[0] - afterZoom[0] - 60) < 1);
        assert.equal(final.saved[2], afterZoom[2]);
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
