const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const cardMakerSource = fs.readFileSync(
    'static/js/card_maker.js',
    'utf8'
);

test('built-in sticker names follow the active variant in every language', () => {
    const catalog = cardMakerSource.slice(
        cardMakerSource.indexOf('    const STICKER_LIBRARY_ITEMS ='),
        cardMakerSource.indexOf('    const STICKER_VARIANT_ICON =')
    );
    const helpers = cardMakerSource.slice(
        cardMakerSource.indexOf('    function iconStickerPath('),
        cardMakerSource.indexOf('    function createStickerLibraryItem(')
    );
    for (const lang of ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW']) {
        const dict = JSON.parse(fs.readFileSync(`static/locales/${lang}.json`, 'utf8'));
        const t = key => key.split('.').reduce((part, id) => part?.[id], dict);
        const { keys, setStickerImage } = vm.runInNewContext(
            `${catalog}\n${helpers}\n({ keys: STICKER_NAME_KEYS, setStickerImage })`, { t }
        );
        const img = { setAttribute(attr, value) { this[attr] = value; } };
        assert.equal(keys.size, Object.keys(dict.cardExport.stickerNames).length, lang);
        const labels = new Set();
        for (const [src, key] of keys) {
            setStickerImage(img, src);
            assert.equal(img['data-i18n-alt'], key);
            assert.ok(img.alt?.trim(), `${lang}: ${src}`);
            assert.equal(img.alt, t(key));
            labels.add(img.alt);
        }
        assert.equal(labels.size, keys.size, `${lang}: stickers must be distinguishable`);
        setStickerImage(img, 'data:image/png;base64,AA==');
        assert.equal(img.alt, dict.cardExport.sticker);
        assert.equal(img['data-i18n-alt'], 'cardExport.sticker');
    }
});

function loadCardMakerRendering({ layered = true, manager = {} } = {}) {
    const sourceHelpers = cardMakerSource.slice(
        cardMakerSource.indexOf('    function getDrawableSourceSize(source) {'),
        cardMakerSource.indexOf('    function isCrossOriginHttpUrl(value) {')
    );
    const drawStart = cardMakerSource.indexOf('    function drawModelWithComposition(');
    const drawEnd = cardMakerSource.indexOf('    // ====== 预览循环 ======', drawStart);
    const drawFunction = cardMakerSource.slice(drawStart, drawEnd);
    const drawableGetter = cardMakerSource.slice(
        cardMakerSource.indexOf('    function getPNGTuberDrawableSource('),
        cardMakerSource.indexOf('    async function waitForImageReady(')
    );
    const canvasGetter = cardMakerSource.slice(
        cardMakerSource.indexOf('    function getModelCanvas()'),
        cardMakerSource.indexOf('    /**\n     * 在截图前确保渲染器输出最新帧')
    );
    const context = {
        window: {
            cardMakerPNGTuberManager: {
                isLayeredActive: () => layered,
                layeredCanvasLogicalWidth: 1200,
                layeredCanvasLogicalHeight: 1600,
                layeredCanvasPadding: 100,
                ...manager
            }
        },
        document: {
            createElement(tagName) {
                return tagName === 'canvas'
                    ? createCanvasWithAlphaBounds(1, 1)
                    : null;
            }
        }
    };
    const source = `(() => {
        let currentModelType = 'pngtuber';
        let pngtuberCardFrame = null;
        const composition = { offsetX: 0, offsetY: 0, scale: 100, rotation: 0 };
        ${sourceHelpers}
        ${drawableGetter}
        ${canvasGetter}
        ${drawFunction}
        return {
            draw: drawModelWithComposition,
            prepare: () => preparePNGTuberCardFrame(window.cardMakerPNGTuberManager),
            getCanvas: getModelCanvas
        };
    })()`;
    return vm.runInNewContext(source, context);
}

function createContext() {
    const calls = [];
    return {
        calls,
        ctx: {
            drawImage(...args) {
                calls.push(args);
            },
            save() {},
            restore() {},
            translate() {},
            rotate() {}
        }
    };
}

function createCanvasWithAlphaBounds(width, height, bounds = { x: 0, y: 0, width: 0, height: 0 }) {
    let data = new Uint8ClampedArray(width * height * 4);
    for (let y = bounds.y; y < bounds.y + bounds.height; y += 1) {
        for (let x = bounds.x; x < bounds.x + bounds.width; x += 1) {
            data.set([x % 256, y % 256, 127, 255], (y * width + x) * 4);
        }
    }
    // Only full-canvas, same-size copies are needed here. Reject unsupported
    // operations rather than silently returning unrealistic pixel data.
    const context = {
        getImageData(x, y, readWidth, readHeight) {
            assert.deepEqual([x, y, readWidth, readHeight], [0, 0, width, height]);
            return { data: data.slice(), width, height };
        },
        drawImage(source, x, y, drawWidth, drawHeight) {
            assert.deepEqual([x, y, drawWidth, drawHeight], [0, 0, width, height]);
            assert.equal(source.width, width);
            assert.equal(source.height, height);
            data.set(source.getContext('2d').getImageData(0, 0, width, height).data);
        }
    };
    return {
        get width() { return width; },
        set width(value) {
            width = value;
            data = new Uint8ClampedArray(width * height * 4);
        },
        get height() { return height; },
        set height(value) {
            height = value;
            data = new Uint8ClampedArray(width * height * 4);
        },
        getContext() {
            return context;
        }
    };
}

test('contains a wide layered PNGTuber after removing logical canvas padding', () => {
    const { draw } = loadCardMakerRendering();
    const { ctx, calls } = createContext();
    draw(ctx, createCanvasWithAlphaBounds(600, 800, { x: 50, y: 50, width: 500, height: 700 }), 600, 800);

    assert.equal(calls.length, 1);
    const [, sx, sy, sw, sh, dx, dy, dw, dh] = calls[0];
    assert.deepEqual({ sx, sy, sw, sh }, { sx: 50, sy: 50, sw: 500, sh: 700 });
    assert.ok(Math.abs(dx - (600 - 500 * (800 / 700)) / 2) < 1e-9);
    assert.equal(dy, 0);
    assert.ok(Math.abs(dw - 500 * (800 / 700)) < 1e-9);
    assert.equal(dh, 800);
});

test('keeps layered pixels that move into the logical padding area', () => {
    const { draw } = loadCardMakerRendering();
    const { ctx, calls } = createContext();
    draw(ctx, createCanvasWithAlphaBounds(600, 800, { x: 0, y: 30, width: 600, height: 740 }), 600, 800);

    const [, sx, sy, sw, sh, dx, dy, dw, dh] = calls[0];
    assert.deepEqual({ sx, sy, sw, sh }, { sx: 0, sy: 30, sw: 600, sh: 740 });
    assert.equal(dx, 0);
    assert.equal(dy, 30);
    assert.equal(dw, 600);
    assert.equal(dh, 740);
});

test('contains a tall ordinary PNGTuber without cropping its source', () => {
    const { draw } = loadCardMakerRendering({ layered: false });
    const { ctx, calls } = createContext();
    draw(ctx, { width: 600, height: 1200 }, 600, 800);

    const [, sx, sy, sw, sh, dx, dy, dw, dh] = calls[0];
    assert.deepEqual({ sx, sy, sw, sh }, { sx: 0, sy: 0, sw: 600, sh: 1200 });
    assert.equal(dx, 100);
    assert.equal(dy, 0);
    assert.equal(dw, 400);
    assert.equal(dh, 800);
});

test('freezes copied pixels and alpha bounds when a layered snapshot is unavailable or empty', () => {
    for (const unavailable of [null, { width: 0, height: 800 }, { width: 600, height: 0 }]) {
        const runtimeCanvas = createCanvasWithAlphaBounds(600, 800, { x: 0, y: 30, width: 600, height: 740 });
        const expectedPixels = runtimeCanvas.getContext('2d').getImageData(0, 0, 600, 800).data;
        let snapshot = createCanvasWithAlphaBounds(60, 80, { x: 0, y: 0, width: 60, height: 80 });
        const api = loadCardMakerRendering({ manager: {
            canvasElement: runtimeCanvas,
            renderLayeredSnapshotCanvas: () => snapshot
        } });
        api.prepare();
        assert.equal(api.getCanvas(), snapshot);

        snapshot = unavailable;
        assert.doesNotThrow(() => api.prepare());
        const frozenCanvas = api.getCanvas();
        assert.notEqual(frozenCanvas, runtimeCanvas);
        assert.deepEqual(
            { width: frozenCanvas.width, height: frozenCanvas.height },
            { width: 600, height: 800 }
        );
        const frozenContext = frozenCanvas.getContext('2d');
        const frozenPixels = frozenContext.getImageData(0, 0, 600, 800).data;
        assert.equal(frozenPixels.length, expectedPixels.length);
        assert.ok(frozenPixels.every((value, index) => value === expectedPixels[index]), 'fallback must copy every RGBA pixel');

        // Resizing clears the runtime bitmap, even when the width is unchanged.
        // Neither the frozen pixels nor the preview/export crop may follow it.
        runtimeCanvas.width = 600;
        assert.ok(runtimeCanvas.getContext('2d').getImageData(0, 0, 600, 800).data.every(value => value === 0));
        assert.deepEqual(frozenContext.getImageData(0, 0, 600, 800).data, expectedPixels);
        const originalGetImageData = frozenContext.getImageData;
        let repeatedReads = 0;
        frozenContext.getImageData = (...args) => {
            repeatedReads += 1;
            return originalGetImageData(...args);
        };
        const { ctx, calls } = createContext();
        api.draw(ctx, api.getCanvas(), 600, 800);
        api.draw(ctx, api.getCanvas(), 1200, 1600);
        assert.equal(calls.length, 2);
        for (const call of calls) {
            assert.equal(call[0], frozenCanvas);
            assert.deepEqual(call.slice(1, 5), [0, 30, 600, 740]);
        }
        assert.equal(repeatedReads, 0);
    }
});

test('reuses a valid layered snapshot and its measured bounds for every render', () => {
    const snapshot = createCanvasWithAlphaBounds(60, 80, { x: 5, y: 5, width: 50, height: 70 });
    const originalGetContext = snapshot.getContext;
    let reads = 0;
    snapshot.getContext = () => {
        reads += 1;
        return originalGetContext();
    };
    const api = loadCardMakerRendering({ manager: {
        canvasElement: { width: 30, height: 40 },
        renderLayeredSnapshotCanvas: (state) => {
            assert.equal(state, 'idle');
            return snapshot;
        }
    } });
    api.prepare();
    const { ctx, calls } = createContext();
    for (let frame = 0; frame < 3; frame += 1) {
        assert.equal(api.getCanvas(), snapshot);
        api.draw(ctx, api.getCanvas(), 600, 800);
    }
    assert.equal(reads, 1);
    assert.equal(calls.length, 3);
    assert.deepEqual(calls[0].slice(1, 5), [5, 5, 50, 70]);
});

async function openLive2DPreview(embed, scale, viewport = {}, adjustments = {}) {
    const model = {
        anchor: { set() {} },
        scale: { x: scale, y: scale, set(x, y = x) { this.x = x; this.y = y; } },
        get height() { return this.scale.y * 7000; }
    };
    const screen = {};
    const renderer = {
        screen, view: { style: {} },
        resize(width, height) { Object.assign(screen, { width, height }); }
    };
    let options;
    const manager = {
        async initPIXI(canvas, container, init) {
            options = init;
            this.pixi_app = { renderer };
        },
        async loadModel() { this.currentModel = model; }
    };
    const loading = cardMakerSource.slice(
        cardMakerSource.indexOf('    async function loadLive2DModel('),
        cardMakerSource.indexOf('    async function loadVRMModel(')
    );
    const resizing = cardMakerSource.slice(
        cardMakerSource.indexOf('    function resizeModelRendererForCard('),
        cardMakerSource.indexOf('    function syncEmbedModelViewport(')
    );
    const api = vm.runInNewContext(loading + resizing + '\n({loadLive2DModel, resizeModelRendererForCard})', {
        window: { live2dManager: manager, innerWidth: 1600, innerHeight: 900, ...viewport },
        composition: Object.freeze({ scale: 100, rotation: 0, offsetX: 0, offsetY: 0, ...adjustments }),
        isEmbedMode: embed, MODEL_PREVIEW_SOURCE_SCALE: 2, CARD_BASE_WIDTH: 600, CARD_BASE_HEIGHT: 800,
        activeModelSourceScale: 2, frameLive2DModelForEmbed() {}
    });
    await api.loadLive2DModel('/test.model3.json');
    return { options, model, renderer, resize: api.resizeModelRendererForCard };
}

test('Live2D card source stays fixed across host resizes and pixel density changes without resetting custom scale', async () => {
    for (const scale of [0.096, 0.15]) {
        const { options, model, renderer, resize } = await openLive2DPreview(false, scale);
        assert.equal(options.resizeMode, 'fixed');
        assert.equal(options.width, 600);
        assert.equal(options.height, 800);
        assert.equal(options.preserveDrawingBuffer, true);
        for (const ratio of [2, 3, 5, 2]) {
            resize('live2d', ratio);
            assert.deepEqual(renderer.screen, { width: 600, height: 800 });
            assert.equal(renderer.resolution, ratio);
            assert.deepEqual([model.x, model.y], [300, 400]);
            assert.deepEqual([model.scale.x, model.scale.y], [scale, scale]);
        }
    }
});

test('only a fresh oversized default model is fitted, never a user scale or adjusted composition', async () => {
    const desktop = { innerWidth: 2560, innerHeight: 1440 };
    const initial = 1080 / 7000;
    const card = await openLive2DPreview(false, initial, desktop);
    assert.ok(Math.abs(card.model.height - 800) < 1e-6);
    card.model.scale.set(0.16);
    card.resize('live2d', 3);
    assert.equal(card.model.scale.x, 0.16);
    for (const adjustment of [{ scale: 135 }, { offsetX: 9 }, { offsetY: -32 }, { rotation: 15 }]) {
        const adjusted = await openLive2DPreview(false, initial, desktop, adjustment);
        assert.equal(adjusted.model.scale.x, initial);
    }
    const custom = await openLive2DPreview(false, 0.17, desktop);
    assert.equal(custom.model.scale.x, 0.17);
});

test('embedded Live2D preview still uses the host viewport', async () => {
    const { options, renderer } = await openLive2DPreview(true, 0.096);
    assert.equal(options.resizeMode ?? 'host-window', 'host-window');
    assert.equal(options.preserveDrawingBuffer, false);
    assert.deepEqual(renderer.screen, { width: 1600, height: 900 });
});

async function loadMMDPreview(mode, idleAnimation, overrides = {}) {
    const calls = [];
    const manager = {
        renderer: {},
        async loadModel() { calls.push('model'); },
        async loadAnimation(path, options) {
            calls.push(path);
            if (path === '/missing.vmd') throw new Error('missing motion');
            if (overrides.loadAnimation) return overrides.loadAnimation(path, options);
            return { name: path };
        },
        playAnimation(mode) { calls.push(`play:${mode}`); },
        pauseAnimation() { calls.push('pause'); }
    };
    const start = cardMakerSource.indexOf('    async function loadMMDIdle');
    const end = cardMakerSource.indexOf('    async function loadPNGTuberModel', start);
    const loadModel = vm.runInNewContext(cardMakerSource.slice(start, end) + '\nloadMMDModel', {
        window: { mmdManager: manager, mmdModuleLoaded: true },
        isEmbedMode: mode === 'embed',
        async fetch(url) { calls.push(url); return { ok: false }; },
        AbortController,
        setTimeout: overrides.setTimeout || setTimeout,
        clearTimeout: overrides.clearTimeout || clearTimeout,
        waitForCondition() {},
        resizeModelRendererForCard() {},
        centerThreeCamera() { calls.push('center'); },
        frameMMDModelForEmbed() { calls.push('frame'); }
    });
    await loadModel('/model.pmx', idleAnimation);
    return calls;
}

test('MMD maker plays the page config idle without fetching character profiles', async () => {
    const calls = await loadMMDPreview('maker', '/idle.vmd');
    assert.deepEqual(calls, ['model', '/idle.vmd', 'play:idle', 'center']);
});

test('MMD card export plays the bundled idle when the selected motion is missing or fails', async () => {
    const fallback = '/static/mmd/animation/wait03.vmd';
    assert.deepEqual(await loadMMDPreview('export'), ['model', fallback, 'play:idle', 'center']);
    const calls = await loadMMDPreview('export', '/missing.vmd');
    assert.deepEqual(calls, ['model', '/missing.vmd', fallback, 'play:idle', 'center']);
});

test('MMD embed keeps the first idle frame paused before measuring the model', async () => {
    const calls = await loadMMDPreview('embed', '/idle.vmd');
    assert.deepEqual(calls, ['model', '/idle.vmd', 'pause', 'frame']);
});

test('MMD preview stops waiting for stalled motions and ignores late results', async () => {
    for (const idle of ['/idle.vmd', '/missing.vmd']) {
        let finish, signal;
        const stall = (url, options) => {
            signal = options?.signal;
            return new Promise(resolve => { finish = resolve; });
        };
        const calls = await loadMMDPreview('maker', idle, {
            // Expire the single deadline after all immediately available responses.
            setTimeout: setImmediate,
            clearTimeout: clearImmediate,
            loadAnimation: stall
        });
        assert.equal(signal.aborted, true);
        const expected = ['model', idle];
        if (idle === '/missing.vmd') expected.push('/static/mmd/animation/wait03.vmd');
        expected.push('center');
        assert.deepEqual(calls, expected);
        finish({ name: 'late' });
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(calls, expected);
    }
});

test('does not clear a newer model context when an older save completes', async () => {
    const bridge = fs.readFileSync('static/js/model_manager/page-bridge.js', 'utf8');
    const start = bridge.indexOf('function captureModelManagerSaveContext(currentState = {}) {');
    const end = bridge.indexOf('// 仅当本页确实保存过配置时', start);
    const helpers = bridge.slice(start, end);
    const source = `(() => {
        let currentModelType = 'live2d';
        let currentLive3dSubType = '';
        let currentModelInfo = { path: '/models/a.model3.json' };
        function captureSettingsSnapshot() {
            return { modelType: currentModelType, stableSetting: 'unchanged' };
        }
        function snapshotsEqual(a, b) {
            return !!a && !!b && Object.keys(a).length === Object.keys(b).length
                && Object.keys(a).every(key => String(a[key]) === String(b[key]));
        }
        ${helpers}
        return {
            capture: captureModelManagerSaveContext,
            isCurrent: isModelManagerSaveContextCurrent,
            setState(type, subType, path) {
                currentModelType = type;
                currentLive3dSubType = subType;
                currentModelInfo = path ? { path } : null;
            }
        };
    })()`;
    const window = { _modelManagerCharacterName: 'A' };
    const api = vm.runInNewContext(source, { window });
    const oldSave = api.capture();
    window._modelManagerCharacterName = 'B';
    assert.equal(oldSave.characterName, 'A', 'a pending save keeps the role that initiated it');
    assert.equal(api.capture().characterName, 'B');
    window._modelManagerCharacterName = 'A';
    let unsaved = true;
    const oldSaveCompletion = Promise.resolve().then(() => {
        if (api.isCurrent(oldSave)) unsaved = false;
    });

    api.setState('pngtuber', '', '/models/b.png');
    await oldSaveCompletion;
    assert.equal(unsaved, true);

    api.setState('live2d', '', '/models/b.model3.json');
    assert.equal(api.isCurrent(oldSave), false);

    api.setState('live2d', '', '/models/a.model3.json');
    assert.equal(api.isCurrent(oldSave), true);
});
