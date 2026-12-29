const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const interactionPath = path.join(projectRoot, 'static', 'live2d', 'live2d-interaction.js');
const corePath = path.join(projectRoot, 'static', 'live2d', 'live2d-core.js');
const performanceStagePath = path.join(projectRoot, 'static', 'avatar', 'avatar-performance-stage.js');
// Keep per-frame output off the Node test runner's child-process channel on Windows.
const testConsole = { ...console, log() {}, debug() {} };

function createHarness({
    widgetModeEnabled = true,
    stealthModeEnabled = true,
    innerWidth = 1000,
    innerHeight = 800,
    platform = '',
    currentDisplay = null,
    controls = {},
    physicalCropState = null,
    desktopRuntime = true,
    interactionActive = true,
    reducedMotion = false,
    snapshotSettledSequence = null,
    timers = null
} = {}) {
    const rafQueue = [];
    const bodyClasses = new Set();
    const listeners = new Map();
    let stealthEnabledState = stealthModeEnabled;
    let snapshotReadCount = 0;

    function Live2DManager() {}
    Live2DManager.prototype.getModelDrawableScreenRects = function(_options, model) {
        return model && typeof model.getBounds === 'function' ? [model.getBounds()] : [];
    };

    const context = {
        Live2DManager,
        console: testConsole,
        setTimeout: timers ? timers.setTimeout : setTimeout,
        AbortController,
        clearTimeout: timers ? timers.clearTimeout : clearTimeout,
        performance: {
            now: () => 0
        },
        requestAnimationFrame: (callback) => {
            rafQueue.push(callback);
            return rafQueue.length;
        },
        CustomEvent: function CustomEvent(type, init = {}) {
            this.type = type;
            this.detail = init.detail;
        },
        window: {
            innerWidth,
            innerHeight,
            screen: { id: 'display-test', width: innerWidth, height: innerHeight },
            devicePixelRatio: 1.25,
            matchMedia: () => ({ matches: reducedMotion }),
            __NEKO_DESKTOP_RUNTIME__: desktopRuntime ? { platform } : null,
            __nekoNiriPetPhysicalCrop: physicalCropState ? {
                getState() {
                    return physicalCropState;
                }
            } : null,
            electronScreen: currentDisplay ? {
                async getCurrentDisplay() {
                    return currentDisplay || null;
                },
                async getDesktopCoordinateSnapshot() {
                    const settledSequence = Array.isArray(snapshotSettledSequence)
                        ? snapshotSettledSequence
                        : null;
                    const settled = settledSequence
                        ? settledSequence[Math.min(snapshotReadCount, settledSequence.length - 1)] === true
                        : true;
                    snapshotReadCount += 1;
                    const display = currentDisplay || {
                        screenX: 0,
                        screenY: 0,
                        bounds: { x: 0, y: 0, width: innerWidth, height: innerHeight },
                        workArea: { x: 0, y: 0, width: innerWidth, height: innerHeight }
                    };
                    const displayBounds = display.bounds || {
                        x: Number(display.screenX) || 0,
                        y: Number(display.screenY) || 0,
                        width: innerWidth,
                        height: innerHeight
                    };
                    const virtualBounds = physicalCropState && physicalCropState.enabled
                        ? physicalCropState.virtualBounds
                        : null;
                    return {
                        version: 2,
                        revision: 1,
                        display: {
                            id: display.id || 'display-test',
                            bounds: displayBounds,
                            workArea: display.workArea || displayBounds,
                            scaleFactor: display.scaleFactor || 1
                        },
                        window: { settled },
                        renderer: {
                            coordinateSpace: virtualBounds ? 'virtual-window-local' : 'window-local',
                            screenOrigin: {
                                x: virtualBounds
                                    ? virtualBounds.x
                                    : (Number.isFinite(Number(display.screenX))
                                        ? Number(display.screenX)
                                        : (Number(displayBounds.x) || 0)),
                                y: virtualBounds
                                    ? virtualBounds.y
                                    : (Number.isFinite(Number(display.screenY))
                                        ? Number(display.screenY)
                                        : (Number(displayBounds.y) || 0))
                            }
                        },
                        crop: virtualBounds ? { cropRevision: Number(physicalCropState.cropRevision) || 0 } : null
                    };
                }
            } : null,
            nekoWidgetMode: {
                isEnabled: () => widgetModeEnabled,
                isStealthEnabled: () => stealthEnabledState
            },
            NekoWidgetInteraction: {
                isActive: () => interactionActive
            },
            addEventListener(type, handler) {
                const handlers = listeners.get(type) || [];
                handlers.push(handler);
                listeners.set(type, handlers);
            },
            dispatchEvent(event) {
                this.lastEvent = event;
                const handlers = listeners.get(event && event.type) || [];
                for (const handler of handlers) {
                    handler(event);
                }
                return true;
            }
        },
        document: {
            body: {
                classList: {
                    add: (name) => bodyClasses.add(name),
                    remove: (name) => bodyClasses.delete(name),
                    contains: (name) => bodyClasses.has(name)
                }
            },
            getElementById: (id) => controls[id] || null
        }
    };
    context.globalThis = context;

    const source = fs.readFileSync(interactionPath, 'utf8');
    vm.runInNewContext(source, context, { filename: interactionPath });

    return {
        Live2DManager,
        rafQueue,
        flushLive2DWheelSave: context.flushLive2DWheelSave,
        bodyClasses,
        window: context.window,
        controls,
        getLive2DPeekViewport: context.getLive2DPeekViewport,
        getLive2DPeekEdgeContact: context.getLive2DPeekEdgeContact,
        getLive2DPeekRotationDegrees: context.getLive2DPeekRotationDegrees,
        getLive2DPeekSideRotationMagnitude: context.getLive2DPeekSideRotationMagnitude,
        refreshLive2DPeekDisplayContext: context.refreshLive2DPeekDisplayContext,
        validateLive2DPeekEdgeContact: context.validateLive2DPeekEdgeContact,
        settleLive2DBaseAtEdgeContact: context.settleLive2DBaseAtEdgeContact,
        getLive2DModelLocalGrabPoint: context.getLive2DModelLocalGrabPoint,
        placeLive2DGrabPointAtPointer: context.placeLive2DGrabPointAtPointer,
        waitForLive2DDesktopCoordinateSettlement: context.waitForLive2DDesktopCoordinateSettlement,
        isLive2DHostModelDragActive: context.isLive2DHostModelDragActive,
        setStealthModeEnabled(enabled) {
            stealthEnabledState = enabled === true;
        }
    };
}

function createInlineStyle(initial = {}) {
    const values = new Map();
    const priorities = new Map();
    Object.entries(initial).forEach(([name, entry]) => {
        const normalized = typeof entry === 'string' ? { value: entry, priority: '' } : entry;
        values.set(name, normalized.value || '');
        priorities.set(name, normalized.priority || '');
    });
    const style = {
        getPropertyValue(name) {
            return values.get(name) || '';
        },
        getPropertyPriority(name) {
            return priorities.get(name) || '';
        },
        setProperty(name, value, priority = '') {
            values.set(name, String(value));
            priorities.set(name, String(priority));
        },
        removeProperty(name) {
            const previous = values.get(name) || '';
            values.delete(name);
            priorities.delete(name);
            return previous;
        }
    };
    Object.defineProperties(style, {
        display: {
            get: () => values.get('display') || '',
            set: (value) => {
                values.set('display', String(value));
                priorities.set('display', '');
            },
            enumerable: true
        },
        pointerEvents: {
            get: () => values.get('pointer-events') || '',
            set: (value) => {
                values.set('pointer-events', String(value));
                priorities.set('pointer-events', '');
            },
            enumerable: true
        }
    });
    return style;
}

function createModel({ x = 0, y = 120, width = 500, height = 600 } = {}) {
    return {
        x,
        y,
        rotation: 0,
        destroyed: false,
        interactive: true,
        scale: { x: 1, y: 1 },
        getBounds() {
            return {
                left: this.x,
                top: this.y,
                right: this.x + width,
                bottom: this.y + height,
                width,
                height
            };
        }
    };
}

function createRotatingModel({ x, y, scaleX = 1, width = 300, height = 600 }) {
    const model = {
        x,
        y,
        rotation: 0,
        destroyed: false,
        interactive: true,
        scale: { x: scaleX, y: 1 },
        transformPoint(localX, localY) {
            const scaledX = localX * this.scale.x;
            return {
                x: this.x + scaledX * Math.cos(this.rotation) - localY * Math.sin(this.rotation),
                y: this.y + scaledX * Math.sin(this.rotation) + localY * Math.cos(this.rotation)
            };
        },
        toGlobal(point) {
            return this.transformPoint(Number(point.x), Number(point.y));
        },
        toLocal(point) {
            const dx = Number(point.x) - this.x;
            const dy = Number(point.y) - this.y;
            const cos = Math.cos(this.rotation);
            const sin = Math.sin(this.rotation);
            return {
                x: (dx * cos + dy * sin) / this.scale.x,
                y: -dx * sin + dy * cos
            };
        },
        getBounds() {
            const points = [
                this.transformPoint(0, 0),
                this.transformPoint(width, 0),
                this.transformPoint(0, height),
                this.transformPoint(width, height)
            ];
            const xs = points.map((point) => point.x);
            const ys = points.map((point) => point.y);
            const left = Math.min(...xs);
            const right = Math.max(...xs);
            const top = Math.min(...ys);
            const bottom = Math.max(...ys);
            return { left, right, top, bottom, width: right - left, height: bottom - top };
        }
    };
    return model;
}

function flushNextFrame(harness, time = 400) {
    const callback = harness.rafQueue.shift();
    assert.equal(typeof callback, 'function');
    callback(time);
}

function assertClose(actual, expected, message, tolerance = 1e-6) {
    assert.ok(
        Math.abs(actual - expected) <= tolerance,
        `${message}: expected ${expected}, got ${actual}`
    );
}

async function waitForQueuedFrame(harness, attempts = 10) {
    for (let attempt = 0; attempt < attempts && harness.rafQueue.length === 0; attempt += 1) {
        await Promise.resolve();
    }
}

function createCoreHarness({
    innerWidth = 1000,
    innerHeight = 800,
    elementsById = {},
    bodyClasses = new Set(),
    getComputedStyle = null,
    fetch,
    clock = Date,
    timers = { setTimeout, clearTimeout },
    physicalCropState = null
} = {}) {
    const context = {
        console: testConsole,
        fetch,
        Date: clock,
        setTimeout: timers.setTimeout, AbortController,
        clearTimeout: timers.clearTimeout,
        PIXI: {
            live2d: {
                Live2DModel: function Live2DModel() {}
            }
        },
        window: {
            innerWidth,
            innerHeight,
            screen: { width: innerWidth, height: innerHeight },
            devicePixelRatio: 1,
            addEventListener() {},
            __nekoNiriPetPhysicalCrop: physicalCropState ? {
                getState() {
                    return physicalCropState;
                }
            } : null,
            __NEKO_IS_ELECTRON_PET__: false,
            getComputedStyle: getComputedStyle || undefined
        },
        document: {
            body: {
                classList: {
                    contains: (name) => bodyClasses.has(name)
                }
            },
            getElementById: (id) => elementsById[id] || null
        }
    };
    context.globalThis = context;
    context.window.PIXI = context.PIXI;

    const source = fs.readFileSync(corePath, 'utf8');
    vm.runInNewContext(source, context, { filename: corePath });

    return {
        Live2DManager: context.window.Live2DManager,
        window: context.window
    };
}

test('physical-crop drag ownership fails closed only after the host declares support', () => {
    const {
        window,
        isLive2DHostModelDragActive,
    } = createHarness();

    assert.equal(isLive2DHostModelDragActive(), false);

    window.__nekoNiriPetPhysicalCrop = {};
    assert.equal(isLive2DHostModelDragActive(), false);

    window.__nekoNiriPetPhysicalCrop = {
        hostModelDragOwnershipVersion: 1,
        isHostModelDragActive: () => false,
    };
    assert.equal(isLive2DHostModelDragActive(), false);

    window.__nekoNiriPetPhysicalCrop.isHostModelDragActive = () => true;
    assert.equal(isLive2DHostModelDragActive(), true);

    window.__nekoNiriPetPhysicalCrop.isHostModelDragActive = () => undefined;
    assert.equal(isLive2DHostModelDragActive(), true);

    delete window.__nekoNiriPetPhysicalCrop.isHostModelDragActive;
    assert.equal(isLive2DHostModelDragActive(), true);

    window.__nekoNiriPetPhysicalCrop.isHostModelDragActive = () => {
        throw new Error('bridge failure');
    };
    assert.equal(isLive2DHostModelDragActive(), true);
});

test('desktop drag settlement waits for two matching settled coordinate snapshots', async () => {
    const harness = createHarness({
        currentDisplay: {
            screenX: 0,
            screenY: 0,
            bounds: { x: 0, y: 0, width: 1000, height: 800 },
            workArea: { x: 0, y: 24, width: 1000, height: 776 }
        },
        snapshotSettledSequence: [false, true, true]
    });
    const settlement = harness.waitForLive2DDesktopCoordinateSettlement(5);

    await waitForQueuedFrame(harness);
    flushNextFrame(harness, 16);
    await waitForQueuedFrame(harness);
    flushNextFrame(harness, 32);

    const context = await settlement;
    assert.equal(context.settled, true);
    assert.equal(context.screenX, 0);
    assert.equal(context.workArea.y, 24);
});

test('drag settlement restores pre-alignment position when locked edge validation fails', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 5, y: 120, width: 500, height: 600 });
    let geometryReadCount = 0;
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 1;
    manager.getModelDrawableScreenRects = () => {
        geometryReadCount += 1;
        return geometryReadCount === 1
            ? [{ left: 5, top: 120, right: 505, bottom: 720, width: 500, height: 600 }]
            : [{ left: 100, top: 120, right: 600, bottom: 720, width: 500, height: 600 }];
    };
    manager._checkAndSwitchDisplay = async () => false;
    manager._checkAndPerformSnap = async () => false;
    const savedPositions = [];
    manager._savePositionAfterInteraction = async () => {
        savedPositions.push({ x: model.x, y: model.y });
    };

    assert.equal(await manager._settleLive2DDragTerminal(model, { dragGeneration: 1 }), true);
    assert.deepEqual(savedPositions, [{ x: 5, y: 120 }]);
    assert.equal(model.x, 5);
    assert.equal(model.y, 120);
    assert.equal(manager.isLive2DPeekActive(), false);
});

test('ambiguous oversize model skips peek and snap while preserving its release position', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: -100, y: 100, width: 1200, height: 600 });
    const savedPositions = [];
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 1;
    manager._checkAndSwitchDisplay = async () => false;
    manager._savePositionAfterInteraction = async () => {
        savedPositions.push({ x: model.x, y: model.y });
    };

    assert.equal(await manager._settleLive2DDragTerminal(model, {
        dragGeneration: 1,
        startScreenPoint: { x: 500, y: 300 },
        releaseScreenPoint: { x: 500, y: 300 }
    }), true);
    assert.deepEqual(savedPositions, [{ x: -100, y: 100 }]);
    assert.equal(model.x, -100);
    assert.equal(model.y, 100);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(harness.rafQueue.length, 0);
});

test('new drag generation cancels an older asynchronous terminal settlement', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    let releaseDisplayCheck;
    let snapCalls = 0;
    let saveCalls = 0;
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 1;
    manager._checkAndSwitchDisplay = () => new Promise((resolve) => {
        releaseDisplayCheck = resolve;
    });
    manager._checkAndPerformSnap = async () => {
        snapCalls += 1;
        return false;
    };
    manager._savePositionAfterInteraction = async () => {
        saveCalls += 1;
    };

    const settlement = manager._settleLive2DDragTerminal(model, { dragGeneration: 1 });
    manager._live2DDragGeneration = 2;
    releaseDisplayCheck(false);

    assert.equal(await settlement, false);
    assert.equal(snapCalls, 0);
    assert.equal(saveCalls, 0);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(harness.rafQueue.length, 0);
});

test('terminal settlement waits for every in-flight display move before snap and save', async () => {
    const harness = createHarness({ widgetModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 100, y: 120, width: 500, height: 600 });
    let resolveDisplaySwitchIdle;
    let snapCalls = 0;
    let saveCalls = 0;
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 1;
    manager._live2DDisplaySwitchIdlePromise = new Promise((resolve) => {
        resolveDisplaySwitchIdle = resolve;
    });
    manager._checkAndSwitchDisplay = async () => false;
    manager._checkAndPerformSnap = async () => {
        snapCalls += 1;
        return false;
    };
    manager._savePositionAfterInteraction = async () => {
        saveCalls += 1;
        return true;
    };
    harness.window.electronScreen = null;

    let settlementFinished = false;
    const settlement = manager._settleLive2DDragTerminal(model, { dragGeneration: 1 })
        .then((result) => {
            settlementFinished = true;
            return result;
        });
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(settlementFinished, false);
    assert.equal(snapCalls, 0);
    assert.equal(saveCalls, 0);

    resolveDisplaySwitchIdle();
    assert.equal(await settlement, true);
    assert.equal(snapCalls, 1);
    assert.equal(saveCalls, 1);
});

function startPowerSavePeekDrag({ offsetX = 1467, offsetY = 113, originX = 1, currentDisplay, timers, width } = {}) {
    const crop = {
        enabled: true, source: 'power-save:peek-activate', offsetX, offsetY,
        virtualBounds: { x: originX, y: 1, width: 1706, height: 1066 }
    };
    const { window, Live2DManager, bodyClasses, rafQueue } = createHarness({
        controls: { 'live2d-canvas': { style: {} } }, physicalCropState: crop, currentDisplay, timers
    });
    window.__NEKO_DESKTOP_RUNTIME__.canReadGlobalCursorScreenPoint = true;
    window.__nekoNiriPetPhysicalCrop.getEventCoordinates = event => ({
        active: true,
        local: { x: event.clientX, y: event.clientY },
        virtual: { x: event.clientX + offsetX, y: event.clientY + offsetY }
    });
    const manager = window.live2dManager = new Live2DManager();
    const model = manager.currentModel = createModel({ x: offsetX + 100, y: offsetY + 200, width });
    const handlers = new Map();
    model.on = (type, fn) => handlers.set(type, fn);
    model.toLocal = p => ({ x: p.x - model.x, y: p.y - model.y });
    model.toGlobal = p => ({ x: p.x + model.x, y: p.y + model.y });
    manager._isModelReadyForInteraction = true;
    const settlements = [];
    manager._settleLive2DDragTerminal = async (_, options) => {
        settlements.push([model.x, model.y, options.releaseScreenPoint.x, options.releaseScreenPoint.y]);
    };
    manager.setupDragAndDrop(model);
    manager._live2DPeekState = { active: true, model, baseX: model.x, baseY: model.y, baseRotation: 0 };
    handlers.get('pointerdown')({
        nativeEvent: { pointerType: 'mouse', screenX: originX + offsetX + 120, screenY: 221 + offsetY },
        data: { global: { x: offsetX + 120, y: offsetY + 220 }, originalEvent: {} }
    });
    // 窗口移到整屏原点后，旧 client 坐标连同按新原点计算的 screen 坐标一起送达。
    const send = (type, x, y, isTrusted = true) => window.dispatchEvent({
        type, isTrusted, pointerType: 'mouse', clientX: x, clientY: y, screenX: originX + x, screenY: 1 + y
    });
    send('pointermove', 140, 344);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.deepEqual([model.x, model.y], [offsetX + 120, offsetY + 324]);
    const bridge = window.__nekoNiriPetPhysicalCrop;
    delete window.__nekoNiriPetPhysicalCrop;
    window.screenX = originX;
    window.screenY = 1;
    return { window, model, send, settlements, bridge, bodyClasses, rafQueue, down: handlers.get('pointerdown') };
}

test('peek release keeps the grab point through stale moves and immediate mouseup', async () => {
    const { window, model, send, settlements } = startPowerSavePeekDrag();
    window.electronScreen = { getCursorPoint: async () => ({ screenX: 1604, screenY: 476 }) };
    for (const [x, y] of [[140, 346], [140, 350], [138, 352], [138, 356], [138, 358], [136, 362]]) {
        send('pointermove', x, y);
        assert.ok(model.x > 1500, 'never render the old local point as a fullscreen position');
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual([model.x, model.y], [x + 1467 - 20, y + 113 - 20]);
    }
    send('pointerup', 135, 363);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(settlements, [[1582, 456, 1603, 477]]);
});

test('peek release returns to ordinary drag after the first fullscreen event on a second display', async () => {
    const { window, model, send } = startPowerSavePeekDrag({ offsetX: 1454, offsetY: 280, originX: -1706 });
    let reads = 0;
    window.electronScreen = { getCursorPoint: async () => {
        reads++;
        return { screenX: -146, screenY: 562 };
    } };
    for (const [x, y] of [[106, 281], [1560, 561]]) {
        send('pointermove', x, y);
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual([model.x, model.y], [1540, 541]);
    }
    send('pointermove', 80, 70);
    assert.deepEqual([model.x, model.y], [60, 50]);
    assert.equal(reads, 2);
});

test('a delayed peek move never overwrites a fast genuine move to the left at release', async () => {
    const { window, model, send, settlements } = startPowerSavePeekDrag();
    let finishMove;
    window.electronScreen = { getCursorPoint: () => new Promise(resolve => { finishMove = resolve; }) };
    send('pointermove', 140, 346);
    window.electronScreen.getCursorPoint = async () => ({ screenX: 137, screenY: 363 });
    send('pointerup', 136, 362);
    await new Promise(resolve => setImmediate(resolve));
    finishMove({ screenX: 1608, screenY: 460 });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(settlements, [[116, 342, 137, 363]]);
    assert.deepEqual([model.x, model.y], [116, 342]);
});

for (const capability of [false, undefined]) {
    test(`peek drag ignores an exposed cursor API without host support (${capability})`, async () => {
        const { window, model, send, settlements } = startPowerSavePeekDrag({ offsetX: 0, offsetY: 280 });
        window.__NEKO_DESKTOP_RUNTIME__.canReadGlobalCursorScreenPoint = capability;
        let reads = 0;
        window.electronScreen = { getCursorPoint: async () => {
            reads++;
            return { screenX: 142, screenY: 348 };
        } };
        send('pointermove', 141, 347);
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual([model.x, model.y], [121, 607]);
        send('pointerup', 142, 348);
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(settlements, [[122, 608, 143, 629]]);
        assert.equal(reads, 0);
    });
}

test('peek release falls back to the last valid position when the cursor bridge fails', async () => {
    const { window, send, settlements } = startPowerSavePeekDrag({ offsetX: 0, offsetY: 280 });
    window.electronScreen = { getCursorPoint: async () => { throw new Error('unavailable'); } };
    send('pointerup', 141, 347);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(settlements, [[121, 607, 142, 628]]);
});

for (const [clientY, cursorY, expectedY] of [[347, 428, 627], [627, 828, 627], [624, 905, 624]]) {
    test(`post-release cursor at y=${cursorY} cannot switch the window used for y=${clientY}`, async () => {
        const { window, send, settlements } = startPowerSavePeekDrag({ offsetX: 0, offsetY: 280 });
        let finish;
        window.electronScreen = { getCursorPoint: () => new Promise(resolve => { finish = resolve; }) };
        send('pointerup', 141, clientY);
        finish({ screenX: 142, screenY: cursorY });
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(settlements, [[121, expectedY - 20, 142, expectedY + 1]]);
    });
}

test('native resize can precede crop removal and synthetic moves do not end coordinate checks', async () => {
    const { window, model, bridge, send, settlements } = startPowerSavePeekDrag();
    window.electronScreen = { getCursorPoint: async () => ({ screenX: 1608, screenY: 460 }) };
    window.__nekoNiriPetPhysicalCrop = bridge;
    send('pointermove', 1607, 459);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([model.x, model.y], [1587, 439]);
    delete window.__nekoNiriPetPhysicalCrop;
    send('pointermove', 1607, 459, false);
    await new Promise(resolve => setImmediate(resolve));
    send('pointerup', 140, 346);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(settlements, [[1587, 439, 1608, 460]]);
});

test('a post-release move onto the other candidate cannot change the release display', async () => {
    const { window, send, settlements } = startPowerSavePeekDrag({ offsetX: 0, offsetY: 280 });
    let finish;
    window.electronScreen = { getCursorPoint: () => new Promise(resolve => { finish = resolve; }) };
    send('pointerup', 141, 627);
    send('pointermove', 141, 907);
    finish({ screenX: 142, screenY: 908 });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(settlements, [[121, 607, 142, 628]]);
});

test('a queued peek move samples the cursor again before choosing the release window', async () => {
    const { window, model, send, settlements } = startPowerSavePeekDrag({ offsetX: 0, offsetY: 280 });
    let finish;
    let reads = 0;
    window.electronScreen = { getCursorPoint: () => {
        if (++reads === 1) return new Promise(resolve => { finish = resolve; });
        return Promise.resolve({ screenX: 142, screenY: 401 });
    } };
    send('pointermove', 141, 344);
    send('pointermove', 141, 385);
    send('pointermove', 141, 400);
    assert.equal(reads, 1);
    finish({ screenX: 142, screenY: 625 });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([model.x, model.y], [121, 380]);
    assert.equal(reads, 2);
    send('pointerup', 141, 400);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(settlements, [[121, 380, 142, 401]]);
});

for (const queued of [true, false]) {
    test(`fast upward peek drag validates the next old-window point (queued: ${queued})`, async () => {
        const { window, model, send, settlements } = startPowerSavePeekDrag({ offsetX: 0, offsetY: 280 });
        const pending = [];
        window.electronScreen = { getCursorPoint: () => new Promise(resolve => pending.push(resolve)) };
        const reply = async () => {
            assert.equal(pending.length, 1);
            pending.shift()({ screenX: 142, screenY: 461 });
            await new Promise(resolve => setImmediate(resolve));
        };
        send('pointermove', 141, 344);
        if (queued) send('pointermove', 141, 180);
        // 系统光标已到达第二个位置，不能把第一次的 344 或第二次的 180 当成整屏坐标。
        await reply();
        assert.deepEqual([model.x, model.y], [121, 440]);
        if (!queued) send('pointermove', 141, 180);
        await reply();
        assert.deepEqual([model.x, model.y], [121, 440]);
        send('pointerup', 141, 180);
        await reply();
        assert.deepEqual(settlements, [[121, 440, 142, 461]]);
    });
}

test('continuous peek moves advance on each cursor reply and keep the latest fullscreen point', async () => {
    const { window, model, send } = startPowerSavePeekDrag({ offsetX: 0, offsetY: 280 });
    const pending = [];
    window.electronScreen = { getCursorPoint: () => new Promise(resolve => pending.push(resolve)) };
    const reply = async (screenX, screenY) => {
        assert.equal(pending.length, 1);
        pending.shift()({ screenX, screenY });
        await new Promise(resolve => setImmediate(resolve));
    };

    send('pointermove', 141, 345);
    send('pointermove', 142, 346);
    send('pointermove', 143, 347);
    await reply(142, 626);
    assert.deepEqual([model.x, model.y], [121, 605]);
    send('pointermove', 144, 348);
    await reply(144, 628);
    assert.deepEqual([model.x, model.y], [123, 607]);
    send('pointermove', 145, 629);
    await reply(145, 629);
    assert.deepEqual([model.x, model.y], [124, 608]);
    send('pointermove', 146, 630);
    await reply(146, 630);
    assert.deepEqual([model.x, model.y], [125, 609]);
    await reply(147, 631);
    assert.deepEqual([model.x, model.y], [126, 610]);
    send('pointermove', 147, 631);
    assert.deepEqual([model.x, model.y], [127, 611]);
    assert.equal(pending.length, 0);
});

function startPeekReleaseWithWheel(releaseX, width = 100, { zoomBeforeRelease = false } = {}) {
    const displays = [
        { id: 'a', bounds: { x: 1, y: 1, width: 1706, height: 1066 } },
        { id: 'b', bounds: { x: 1707, y: 1, width: 1706, height: 1066 } }
    ];
    const currentDisplay = { ...displays[0] };
    let snapTimer;
    const timers = {
        setTimeout(callback) { snapTimer = callback; return callback; },
        clearTimeout() { snapTimer = null; }
    };
    const harness = startPowerSavePeekDrag({ currentDisplay, timers, width });
    const { window, model, send, bridge } = harness;
    bridge.getState().enabled = false;
    window.innerWidth = currentDisplay.bounds.width;
    window.innerHeight = currentDisplay.bounds.height;
    const manager = window.live2dManager;
    delete manager._settleLive2DDragTerminal;
    manager._lastLoadedModelPath = 'peek.model3.json';
    manager.saveUserPreferences = async () => true;
    let finish;
    const hints = [];
    const moves = [];
    const snaps = [];
    window.NekoAvatarMultiScreenDragHint = {
        recordPointerEdgeRelease: (kind, point) => hints.push([kind, point.screenX, point.screenY])
    };
    window.electronScreen.getCursorPoint = () => new Promise(resolve => { finish = resolve; });
    window.electronScreen.getAllDisplays = async () => displays;
    window.electronScreen.moveWindowToDisplay = async (x, y) => {
        moves.push([x, y]);
        Object.assign(currentDisplay, displays[1]);
        return { success: true, sameDisplay: false, windowBounds: currentDisplay.bounds };
    };
    model.scale.set = value => { model.scale.x = model.scale.y = value; };
    const localBounds = model.getBounds();
    model.toLocal = p => ({ x: (p.x - model.x) / model.scale.x, y: (p.y - model.y) / model.scale.y });
    model.toGlobal = p => ({ x: model.x + p.x * model.scale.x, y: model.y + p.y * model.scale.y });
    model.getBounds = () => {
        const { x: right, y: bottom } = model.toGlobal({ x: localBounds.width, y: localBounds.height });
        return { left: model.x, top: model.y, right, bottom, width: right - model.x, height: bottom - model.y };
    };
    model.hitTest = () => ['body'];
    manager.pixi_app = { view: { addEventListener() {} } };
    manager._checkAndPerformSnap = async () => {
        snaps.push(currentDisplay.id);
        model.x = 1350;
        return true;
    };
    manager.setupWheelZoom(model);
    const wheel = deltaY => manager.pixi_app.view.lastWheelListener({
        clientX: 1607, clientY: 457, deltaY, preventDefault() {}
    });
    if (zoomBeforeRelease) wheel(-100);
    send('pointerup', releaseX, 344);
    const reply = async () => {
        finish({ screenX: releaseX + 1468, screenY: 458 });
        await new Promise(resolve => setImmediate(resolve));
    };
    const runSnap = () => {
        const callback = snapTimer;
        snapTimer = null;
        return callback?.();
    };
    const settle = async () => {
        for (let i = 0; i < 45 && harness.rafQueue.length; i++) {
            flushNextFrame(harness);
            await new Promise(resolve => setImmediate(resolve));
        }
        assert.equal(harness.rafQueue.length, 0);
    };
    return { ...harness, wheel, reply, hints, moves, snaps, runSnap, settle };
}

test('wheel zoom takes ownership of position while a peek release is awaiting the cursor', async () => {
    const { model, wheel, reply, hints, moves, snaps, runSnap, settle } = startPeekReleaseWithWheel(140);
    wheel(-100);
    assert.equal(model.scale.x, 1.08);
    await reply();
    assert.deepEqual([model.x, model.y], [1587, 437]);
    assert.deepEqual(hints, [['live2d', 1608, 458]]);
    assert.deepEqual(moves, []);
    await settle();
    await runSnap();
    assert.deepEqual(snaps, ['a']);
});

test('zooming in and back out before a peek reply preserves a completed wheel snap', async () => {
    const { model, wheel, reply, runSnap, snaps, hints, settle } = startPeekReleaseWithWheel(140);
    wheel(-100);
    wheel(100);
    assert.equal(model.scale.x, 1);
    await runSnap();
    assert.equal(model.x, 1350);
    await reply();
    await settle();
    assert.equal(model.x, 1350);
    assert.deepEqual(snaps, ['a']);
    assert.deepEqual(hints, [['live2d', 1608, 458]]);
});

test('wheel zoom leaves the corrected peek release hint and display switch intact', async () => {
    const drag = startPeekReleaseWithWheel(300);
    drag.wheel(-100);
    await drag.runSnap();
    await drag.reply();
    assert.deepEqual(drag.hints, [['live2d', 1768, 458]]);
    assert.deepEqual(drag.moves, [[1768, 458]]);
    flushNextFrame(drag);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([drag.model.x, drag.model.y], [1350 - 1706, 437]);
    await drag.settle();
    await drag.runSnap();
    assert.deepEqual(drag.snaps, ['a', 'b']);
});

test('wheel zoom before the curtain rises keeps the corrected release on the target display', async () => {
    const drag = startPeekReleaseWithWheel(300);
    drag.wheel(-100);
    drag.bodyClasses.add('neko-gal-curtain-on');
    drag.model.getBounds = () => ({ x: 5000, y: 3000, width: 25, height: 60 });
    await drag.reply();
    assert.deepEqual(drag.hints, [['live2d', 1768, 458]]);
    assert.deepEqual(drag.moves, [[1768, 458]]);
    flushNextFrame(drag);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([drag.model.x, drag.model.y, drag.model.scale.x], [1587 - 1706, 437, 1.08]);
    await drag.settle();
    await drag.runSnap();
    assert.deepEqual(drag.snaps, ['b']);
});

test('theater camera movement does not change the zoomed desktop edge or saved scale', async () => {
    const drag = startPeekReleaseWithWheel(140, 115);
    const manager = drag.window.live2dManager;
    const events = [];
    manager._savePositionAfterInteraction = async () => events.push(['save', drag.model.x, drag.model.scale.x]);
    manager._tryApplyLive2DPeek = async (_, contact) => events.push(['peek', contact.side, contact.geometry.width]);
    drag.wheel(-100);
    drag.bodyClasses.add('neko-gal-curtain-on');
    drag.model.getBounds = () => ({ x: 5000, y: 3000, width: 25, height: 60 });
    await drag.reply();
    await drag.settle();
    await drag.runSnap();
    assert.equal(events.length, 2);
    assert.deepEqual(events[0], ['save', 1706 - 115 * 1.08, 1.08]);
    assert.equal(events[1][1], 'right');
    assert.ok(Math.abs(events[1][2] - 115 * 1.08) < 1e-6);
    assert.deepEqual(drag.snaps, []);
});

test('wheel debounce before the peek cursor reply ignores the new theater camera', async () => {
    const drag = startPeekReleaseWithWheel(300);
    const manager = drag.window.live2dManager;
    delete manager._checkAndPerformSnap;
    const saves = [];
    manager.saveUserPreferences = async (_, position, scale) => {
        saves.push([position.x, position.y, scale.x]);
        return true;
    };
    drag.wheel(-100);
    drag.bodyClasses.add('neko-gal-curtain-on');
    drag.model.getBounds = () => ({ x: 5000, y: 3000, width: 25, height: 60 });
    const snapping = drag.runSnap();
    await new Promise(resolve => setImmediate(resolve));
    await drag.settle();
    await snapping;
    assert.deepEqual(saves, [[1587, 437, 1.08]]);
    await drag.reply();
    await drag.settle();
    assert.deepEqual(drag.moves, [[1768, 458]]);
    assert.equal(saves.length, 2);
    assert.ok(saves[1][0] >= 0 && saves[1][0] < 1706);
    assert.deepEqual(saves[1].slice(1), [437, 1.08]);
    assert.equal(manager._live2DReleaseGeometry, null);
});

for (const phase of ['before cursor reply', 'after settlement', 'after blur']) {
    test(`wheel queued before pointerup ignores theater bounds when the timer runs ${phase}`, async () => {
        const drag = startPeekReleaseWithWheel(140, 100, { zoomBeforeRelease: true });
        const manager = drag.window.live2dManager;
        delete manager._checkAndPerformSnap;
        const saves = [];
        manager.saveUserPreferences = async (_, position, scale) => {
            saves.push([position.x, position.y, scale.x]);
            return true;
        };
        assert.equal(drag.model.scale.x, 1.08);
        if (phase === 'after blur') drag.send('blur', 140, 344);
        if (phase !== 'before cursor reply') {
            await drag.reply();
            await drag.settle();
            assert.equal(manager._live2DReleaseGeometry, null);
        }
        drag.bodyClasses.add('neko-gal-curtain-on');
        drag.model.getBounds = () => ({ x: 5000, y: 3000, width: 25, height: 60 });
        const timer = drag.runSnap();
        await new Promise(resolve => setImmediate(resolve));
        await drag.settle();
        await timer;
        if (phase === 'before cursor reply') {
            await drag.reply();
            await drag.settle();
        }
        const wheel = [1587, 437, 1.08];
        const release = [1607 - 20 * 1.08, 457 - 20 * 1.08, 1.08];
        const expected = phase === 'after blur' ? [wheel] : phase === 'after settlement' ? [release] : [wheel, release];
        assert.deepEqual(saves, expected);
        assert.deepEqual([drag.model.x, drag.model.y, drag.model.scale.x], expected.at(-1));
    });
}

test('a new drag supersedes the pending settlement after a peek display switch', async () => {
    const drag = startPeekReleaseWithWheel(300);
    drag.wheel(-100);
    await drag.reply();
    flushNextFrame(drag);
    await new Promise(resolve => setImmediate(resolve));
    drag.down({ data: { global: { x: 30, y: 500 }, originalEvent: { screenX: 1737, screenY: 501 } } });
    drag.send('pointermove', 230, 550);
    const position = [drag.model.x, drag.model.y];
    await drag.settle();
    await drag.runSnap();
    assert.deepEqual(drag.snaps, []);
    assert.deepEqual([drag.model.x, drag.model.y], position);
});

test('a pending snap from the old display cannot reposition the model after the peek release switches screens', async () => {
    const drag = startPeekReleaseWithWheel(300);
    const manager = drag.window.live2dManager;
    delete manager._checkAndPerformSnap;
    const saves = [];
    manager._savePositionAfterInteraction = async () => { saves.push(drag.model.x); };
    let finishSnap;
    manager._checkSnapRequired = () => new Promise(resolve => { finishSnap = resolve; });
    drag.wheel(-100);
    const oldSnap = drag.runSnap();
    await drag.reply();
    flushNextFrame(drag);
    await new Promise(resolve => setImmediate(resolve));
    finishSnap({ startX: 1587, startY: 437, targetX: 1350, targetY: 437 });
    await new Promise(resolve => setImmediate(resolve));
    await oldSnap;
    assert.deepEqual([drag.model.x, drag.model.y], [1587 - 1706, 437]);
    assert.deepEqual(saves, []);
    manager._checkSnapRequired = async () => null;
    await drag.settle();
    await drag.runSnap();
    assert.deepEqual(saves, [1587 - 1706]);
});

test('display selection uses the release but reprojects the wheel snap completed during lookup', async () => {
    const drag = startPeekReleaseWithWheel(300);
    const screen = drag.window.electronScreen;
    const getDisplays = screen.getAllDisplays;
    let finishLookup;
    screen.getAllDisplays = () => new Promise(resolve => { finishLookup = resolve; });
    drag.wheel(-100);
    await drag.reply();
    await drag.runSnap();
    assert.equal(drag.model.x, 1350);
    finishLookup(await getDisplays());
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(drag.moves, [[1768, 458]]);
    flushNextFrame(drag);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(drag.model.x, 1350 - 1706);
    await drag.settle();
});

test('a scaled model still touching the edge re-enters peek once after a delayed release', async () => {
    const drag = startPeekReleaseWithWheel(140, 150);
    const manager = drag.window.live2dManager;
    const events = [];
    manager._savePositionAfterInteraction = async () => events.push(['save', drag.model.x, drag.model.scale.x]);
    manager._tryApplyLive2DPeek = async (_, contact) => events.push(['peek', contact.side]);
    drag.wheel(-100);
    await drag.reply();
    await drag.settle();
    await drag.runSnap();
    assert.deepEqual(events, [['save', 1706 - 150 * 1.08, 1.08], ['peek', 'right']]);
    assert.equal(drag.model.toGlobal({ x: 150, y: 0 }).x, 1706);
    assert.deepEqual(drag.snaps, []);
});

test('a failed wheel preference request does not suppress the same-display release save', async () => {
    const drag = startPeekReleaseWithWheel(140);
    const manager = drag.window.live2dManager;
    const saves = [];
    manager._checkAndPerformSnap = async () => false;
    manager.saveUserPreferences = async (_, position, scale) => {
        saves.push([position.x, scale.x]);
        return saves.length > 1;
    };
    drag.wheel(-100);
    await drag.runSnap();
    assert.deepEqual(saves, [[1587, 1.08]]);
    await drag.reply();
    await drag.settle();
    assert.deepEqual(saves, [[1587, 1.08], [1587, 1.08]]);
});

for (const [phase, deltaY] of [['save', -100], ['peek', -100], ['save', 100]]) {
    test(`wheel zoom during edge ${phase} (deltaY=${deltaY}) rechecks geometry without switching twice`, async () => {
        const drag = startPeekReleaseWithWheel(140, 150);
        const manager = drag.window.live2dManager;
        const saves = [];
        const edges = [];
        let lookupCount = 0;
        const getDisplays = drag.window.electronScreen.getAllDisplays;
        drag.window.electronScreen.getAllDisplays = () => { lookupCount++; return getDisplays(); };
        let resume;
        const wait = () => new Promise(resolve => { resume = resolve; });
        manager._checkAndPerformSnap = async () => false;
        const getDisplay = drag.window.electronScreen.getCurrentDisplay;
        drag.window.electronScreen.getCurrentDisplay = async () => {
            if (phase === 'save' && !resume) await wait();
            return getDisplay();
        };
        manager.saveUserPreferences = async (_, position, scale) => {
            saves.push([position.x, scale.x]);
            return true;
        };
        manager._tryApplyLive2DPeek = async (model, contact, options) => {
            if (phase === 'peek' && !resume) await wait();
            if (options.isCurrentSettlement()) edges.push([contact.side, model.getBounds().right]);
        };
        await drag.reply();
        await drag.settle();
        assert.equal(drag.model.x, 1556);
        drag.wheel(deltaY);
        resume();
        await new Promise(resolve => setImmediate(resolve));
        await drag.settle();
        await drag.runSnap();
        assert.equal(lookupCount, 1);
        const stillTouches = deltaY < 0;
        assert.deepEqual(edges, stillTouches ? [['right', 1706]] : []);
        assert.deepEqual(saves.at(-1), stillTouches ? [1544, 1.08] : [1556, 1 / 1.08]);
    });
}

test('an unsettled target display prevents both wheel and release writes', async () => {
    const drag = startPeekReleaseWithWheel(300);
    const screen = drag.window.electronScreen;
    const snapshot = screen.getDesktopCoordinateSnapshot;
    screen.getDesktopCoordinateSnapshot = async () => {
        const state = await snapshot();
        if (state.display.id === 'b') state.window.settled = false;
        return state;
    };
    const manager = drag.window.live2dManager;
    let saves = 0;
    manager._checkAndPerformSnap = async () => false;
    manager._savePositionAfterInteraction = async () => { saves++; };
    drag.wheel(-100);
    await drag.reply();
    await drag.settle();
    await drag.runSnap();
    assert.deepEqual(drag.moves, [[1768, 458]]);
    assert.equal(saves, 0);
});

test('a cancelled follow-up drag cannot lose the settled zoom or save the cancelled position', async () => {
    const drag = startPeekReleaseWithWheel(140);
    const manager = drag.window.live2dManager;
    const saves = [];
    manager._checkAndPerformSnap = async () => false;
    manager.saveUserPreferences = async (_, position, scale) => {
        saves.push([position.x, scale.x]);
        return true;
    };
    drag.wheel(-100);
    await drag.reply();
    await drag.settle();
    assert.deepEqual(saves, [[1587, 1.08]]);
    drag.down({ data: { global: { x: 1607, y: 457 }, originalEvent: { screenX: 1608, screenY: 458 } } });
    drag.send('pointermove', 1300, 550);
    assert.notEqual(drag.model.x, 1587);
    drag.send('pointercancel', 1300, 550);
    await drag.runSnap();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(saves, [[1587, 1.08]]);
});

for (const phase of ['measure', 'save']) {
    test(`cancelled second drag preserves the earlier zoom interrupted during ${phase}`, async () => {
        const drag = startPeekReleaseWithWheel(140);
        const manager = drag.window.live2dManager;
        let resume;
        const wait = () => new Promise(resolve => { resume = resolve; });
        manager._checkAndPerformSnap = async () => {
            if (phase === 'measure') await wait();
            return false;
        };
        const getDisplay = drag.window.electronScreen.getCurrentDisplay;
        drag.window.electronScreen.getCurrentDisplay = async () => {
            if (phase === 'save' && !resume) await wait();
            return getDisplay();
        };
        const saves = [];
        manager.saveUserPreferences = async (_, position, scale) => {
            saves.push([position.x, position.y, scale.x]);
            return true;
        };
        drag.wheel(-100);
        await drag.reply();
        await drag.settle();
        assert.equal(typeof resume, 'function');
        drag.down({ data: { global: { x: 1607, y: 457 }, originalEvent: { screenX: 1608, screenY: 458 } } });
        drag.send('pointermove', 1300, 550);
        assert.notEqual(drag.model.x, 1587);
        if (phase === 'measure') {
            resume();
            await new Promise(resolve => setImmediate(resolve));
        }
        drag.send('pointercancel', 1300, 550);
        if (phase === 'save') resume();
        await new Promise(resolve => setImmediate(resolve));
        await drag.runSnap();
        assert.deepEqual(saves, [[1587, 437, 1.08]]);
    });
}

function cancelMovedDrag(drag, x) {
    drag.down({ data: { global: { x: 1607, y: 457 }, originalEvent: { screenX: 1608, screenY: 458 } } });
    drag.send('pointermove', x, 550);
    drag.send('pointercancel', x, 550);
}

for (const scenario of ['ordinary zoom', 'peek handoff', 'newer zoom']) {
    test(`a pending ${scenario} survives consecutive cancellations during display lookup`, async () => {
        const drag = startPeekReleaseWithWheel(140);
        const manager = drag.window.live2dManager;
        const saves = [];
        let finishMeasure;
        manager._checkAndPerformSnap = async () => false;
        if (scenario !== 'ordinary zoom') {
            manager._checkAndPerformSnap = () => new Promise(resolve => { finishMeasure = resolve; });
            drag.wheel(-100);
        }
        await drag.reply();
        await drag.settle();
        if (scenario !== 'peek handoff') drag.wheel(-100);
        const expectedScale = scenario === 'newer zoom' ? 1.08 * 1.08 : 1.08;
        assert.equal(drag.model.scale.x, expectedScale);
        const display = await drag.window.electronScreen.getCurrentDisplay();
        let finishLookup;
        const lookup = new Promise(resolve => { finishLookup = resolve; });
        drag.window.electronScreen.getCurrentDisplay = () => lookup;
        manager.saveUserPreferences = async (_, position, scale) => {
            saves.push([position.x, position.y, scale.x, scale.y]);
            return true;
        };
        cancelMovedDrag(drag, 1300);
        cancelMovedDrag(drag, 1400);
        finishMeasure?.(false);
        finishLookup(display);
        await new Promise(resolve => setImmediate(resolve));
        await drag.runSnap();
        assert.deepEqual(saves, [[1587, 437, expectedScale, expectedScale]]);
    });
}

for (const takeover of ['cancelled pinch', 'curtain-blocked drag']) {
    test(`a ${takeover} preserves both position and scale of the earlier wheel zoom`, async () => {
        const drag = startPeekReleaseWithWheel(140);
        const manager = drag.window.live2dManager;
        const saves = [];
        let finishMeasure;
        manager._checkAndPerformSnap = () => new Promise(resolve => { finishMeasure = resolve; });
        manager.saveUserPreferences = async (_, position, scale) => {
            saves.push([position.x, scale.x]);
            return true;
        };
        drag.wheel(-100);
        await drag.reply();
        await drag.settle();
        if (takeover === 'cancelled pinch') {
            const center = { clientX: 1607, clientY: 457 };
            const points = [{ clientX: 1597, clientY: 457 }, { clientX: 1617, clientY: 457 }];
            drag.window.NekoModelTouchGestures = { install: (_, handlers) => handlers, midpoint: () => center };
            manager.setupTouchZoom(drag.model);
            manager._touchGestures.begin(points);
            manager._touchGestures.move(points, { center, ratio: 1.25 });
            assert.equal(drag.model.scale.x, 1.08 * 1.25);
            manager._touchGestures.end(null, { cancelled: true, pinched: true, moved: true });
        } else {
            drag.down({ data: { global: { x: 1607, y: 457 }, originalEvent: { screenX: 1608, screenY: 458 } } });
            drag.bodyClasses.add('neko-gal-curtain-on');
            drag.send('pointermove', 1300, 550);
            drag.send('pointerup', 1300, 550);
        }
        finishMeasure(false);
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(saves, [[1587, 1.08]]);
    });
}

test('a late display lookup cannot enqueue a stale preference after a newer one', async () => {
    const { window, Live2DManager } = createHarness();
    const manager = new Live2DManager();
    manager.currentModel = createModel({ x: 1556 });
    manager._lastLoadedModelPath = 'peek.model3.json';
    const positions = [];
    const lookups = [];
    window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => lookups.push(resolve)) };
    manager.saveUserPreferences = async (_, position) => {
        positions.push(position.x);
        return true;
    };
    const first = manager._savePositionAfterInteraction();
    manager.currentModel.x = 1544;
    const second = manager._savePositionAfterInteraction();
    lookups[1](null);
    await second;
    lookups[0](null);
    await first;
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(positions, [1544]);
});

function createPositionSaveHarness(fetch, timers, clock, defaultPosition = () => ({ x: 500, y: 400 })) {
    const { window, Live2DManager } = createCoreHarness({ fetch, timers, clock });
    const interaction = createHarness();
    const manager = new Live2DManager();
    manager._savePositionAfterInteraction = interaction.Live2DManager.prototype._savePositionAfterInteraction;
    manager.currentModel = createModel({ x: 1556 });
    manager.currentModel.anchor = { set() {} };
    manager.currentModel.scale.set = value => { manager.currentModel.scale.x = manager.currentModel.scale.y = value; };
    manager.pixi_app = { renderer: { screen: { width: 1000, height: 800 } } };
    manager._lastLoadedModelPath = 'peek.model3.json';
    if (defaultPosition) window.nekoDesktopLive2dDefaultPosition = defaultPosition;
    return { manager, window: interaction.window, coreWindow: window };
}

test('preference writes for a model finish in order even if the first request fails', async () => {
    const positions = [];
    let rejectFirst, sentSecond;
    const second = new Promise(resolve => { sentSecond = resolve; });
    const { manager } = createPositionSaveHarness(async (_, request) => {
        positions.push(JSON.parse(request.body).position.x);
        if (positions.length === 1) return new Promise((_, reject) => { rejectFirst = reject; });
        sentSecond();
        return { json: async () => ({ success: true }) };
    });
    await manager._savePositionAfterInteraction();
    manager.currentModel.x = 1544;
    await manager._savePositionAfterInteraction();
    manager.currentModel.x = 1500;
    assert.deepEqual(positions, [1556]);
    rejectFirst(new Error('first request failed'));
    await second;
    assert.deepEqual(positions, [1556, 1544]);
});

for (const phase of ['request', 'response body']) {
    test(`a stalled preference ${phase} times out before the queued reset`, async () => {
        const timers = new Set();
        const positions = [];
        const { manager } = createPositionSaveHarness(async (_, request) => {
            positions.push(JSON.parse(request.body).position.x);
            if (positions.length > 1) return { json: async () => ({ success: true }) };
            const hang = () => new Promise((_, reject) => {
                request.signal?.addEventListener('abort', () => reject(request.signal.reason));
            });
            return phase === 'request' ? hang() : { json: hang };
        }, {
            setTimeout(callback, ms) {
                if (ms === 0) return setTimeout(callback, ms);
                const timer = { callback, ms };
                timers.add(timer);
                return timer;
            },
            clearTimeout(timer) { timers.delete(timer); }
        });
        await manager._savePositionAfterInteraction();
        await new Promise(resolve => setImmediate(resolve));
        const reset = manager.resetModelPosition();
        assert.deepEqual(positions, [1556]);
        assert.deepEqual([...timers].map(timer => timer.ms), [5000]);
        [...timers][0].callback();
        await reset;
        assert.deepEqual(positions, [1556, 500]);
        assert.equal(timers.size, 0);
    });
}

for (const next of ['none', 'newer drag']) {
    test(`a slow reset keeps its transfer until superseded after the queue deadline: ${next}`, async () => {
        const positions = [];
        let timer, signal, deliver;
        const { manager } = createPositionSaveHarness(async (_, request) => {
            const x = JSON.parse(request.body).position.x;
            if (x === 500) {
                signal = request.signal;
                await new Promise((resolve, reject) => {
                    deliver = resolve;
                    signal.addEventListener('abort', () => reject(signal.reason));
                });
            }
            positions.push(x);
            return { json: async () => ({ success: true }) };
        }, {
            setTimeout(fn, ms) {
                if (ms === 0) return setTimeout(fn, 0);
                timer = fn;
                return fn;
            },
            clearTimeout(fn) { if (timer === fn) timer = null; }
        });
        const reset = manager.resetModelPosition();
        await new Promise(resolve => setImmediate(resolve));
        timer();
        assert.equal(signal.aborted, false);
        if (next === 'newer drag') {
            await manager.saveUserPreferences(manager._lastLoadedModelPath,
                { x: 700, y: 400 }, manager.currentModel.scale, null, null, null, undefined, { autoSave: true });
            assert.equal(signal.aborted, true);
        } else deliver();
        await reset;
        assert.deepEqual(positions, next === 'none' ? [500] : [700]);
        assert.equal(timer, null);
    });
}

test('reset saves after queued drag positions and before a subsequent drag', async () => {
    const writes = [];
    let finishFirst;
    const { manager } = createPositionSaveHarness(async (_, request) => {
        writes.push(JSON.parse(request.body));
        if (writes.length === 1) await new Promise(resolve => { finishFirst = resolve; });
        return { json: async () => ({ success: true }) };
    });
    await manager._savePositionAfterInteraction();
    manager.currentModel.x = 1544;
    await manager._savePositionAfterInteraction();
    const reset = manager.resetModelPosition();
    assert.equal(manager.currentModel.x, 500);
    const resetScale = manager.currentModel.scale.x;
    manager.currentModel.x = 620;
    await manager._savePositionAfterInteraction();
    assert.deepEqual(writes.map(w => w.position.x), [1556]);
    finishFirst();
    await reset;
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(writes.map(w => [w.position.x, w.scale.x]), [
        [1556, 1], [1544, 1], [500, resetScale], [620, resetScale]
    ]);
    assert.deepEqual(writes[2].viewport, { width: 1000, height: 800 });
});

test('reset invalidates a delayed display lookup for the pre-reset position', async () => {
    const positions = [];
    const { manager, window } = createPositionSaveHarness(async (_, request) => {
        positions.push(JSON.parse(request.body).position.x);
        return { json: async () => ({ success: true }) };
    });
    let finishLookup;
    window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => { finishLookup = resolve; }) };
    const pending = manager._savePositionAfterInteraction();
    await manager.resetModelPosition();
    finishLookup(null);
    await pending;
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(positions, [500]);
});

test('a manual save lands after pending and queued automatic writes for the same model', async () => {
    const writes = [];
    const persisted = new Map();
    let finishFirst;
    const { manager } = createPositionSaveHarness(async (_, request) => {
        const body = JSON.parse(request.body);
        writes.push(body);
        if (writes.length === 1) await new Promise(resolve => { finishFirst = resolve; });
        persisted.set(body.model_path, body.position.x);
        return { json: async () => ({ success: true }) };
    });
    await manager._savePositionAfterInteraction();
    manager.currentModel.x = 900;
    await manager._savePositionAfterInteraction();
    const position = { x: 700, y: 480 };
    const manual = manager.saveUserPreferences(manager._lastLoadedModelPath, position, manager.currentModel.scale);
    position.x = 123;
    const other = manager.saveUserPreferences('other.model3.json', position, manager.currentModel.scale);
    await new Promise(resolve => setImmediate(resolve));
    const sentBeforeResume = writes.map(w => w.position.x);
    finishFirst();
    assert.equal(await other, true);
    assert.equal(await manual, true);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(persisted.get(manager._lastLoadedModelPath), 700);
    assert.equal(persisted.get('other.model3.json'), 123);
    assert.deepEqual(sentBeforeResume, [1556, 123]);
    assert.deepEqual(writes.map(w => w.position.x), [1556, 123, 900, 700]);
});

test('a later drag waits for manual persistence but not a delayed confirmation body', async () => {
    const positions = [];
    let finishWrite, finishBody;
    const { manager } = createPositionSaveHarness(async (_, request) => {
        const x = JSON.parse(request.body).position.x;
        if (x === 700) await new Promise(resolve => { finishWrite = resolve; });
        positions.push(x);
        return { json: async () => {
            if (x === 700) await new Promise(resolve => { finishBody = resolve; });
            return { success: true };
        } };
    });
    const manual = manager.saveUserPreferences(manager._lastLoadedModelPath, { x: 700, y: 480 }, manager.currentModel.scale);
    await manager._savePositionAfterInteraction();
    await new Promise(resolve => setImmediate(resolve));
    const beforeWrite = positions.slice();
    finishWrite();
    await new Promise(resolve => setImmediate(resolve));
    const beforeBody = positions.slice();
    finishBody();
    assert.equal(await manual, true);
    assert.deepEqual(beforeWrite, []);
    assert.deepEqual(beforeBody, [700, 1556]);
});

test('a stalled manual request releases the queue without aborting its own confirmation', async () => {
    const timers = new Set();
    const positions = [];
    let finishManual;
    const { manager } = createPositionSaveHarness(async (_, request) => {
        const x = JSON.parse(request.body).position.x;
        positions.push(x);
        if (x === 700) await new Promise((resolve, reject) => {
            request.signal?.addEventListener('abort', () => reject(request.signal.reason));
            finishManual = resolve;
        });
        return { json: async () => ({ success: true }) };
    }, {
        setTimeout(callback, ms) { const timer = { callback, ms }; timers.add(timer); return timer; },
        clearTimeout(timer) { timers.delete(timer); }
    });
    const manual = manager.saveUserPreferences(manager._lastLoadedModelPath, { x: 700, y: 480 }, manager.currentModel.scale);
    const reset = manager.resetModelPosition();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(positions, [700]);
    assert.deepEqual([...timers].map(timer => timer.ms), [5000]);
    [...timers][0].callback();
    await reset;
    assert.deepEqual(positions, [700, 500]);
    assert.equal(timers.size, 0);
    finishManual();
    assert.equal(await manual, true);
});

function installModelSaveHandler(context) {
    const source = fs.readFileSync(path.join(projectRoot, 'static/js/model_manager/page-controller.js'), 'utf8');
    const bridge = fs.readFileSync(path.join(projectRoot, 'static/js/model_manager/page-bridge.js'), 'utf8');
    const resolveRole = bridge.indexOf('async function resolveModelManagerCharacterName(');
    const snapshot = bridge.indexOf('function _getSelectedIdleAnimationsGlobal(');
    const check = bridge.indexOf('function isModelManagerSaveContextCurrent(');
    const roleState = source.indexOf('let characterRevision = 0;');
    const getRole = source.indexOf('async function getCharacterName()');
    const binding = source.indexOf('async function saveModelToCharacter(');
    const handler = source.indexOf('let savingInProgress = false;');
    const exit = source.indexOf('async function prepareModelManagerExit(');
    context.userModelSelectionGeneration = context.modelDisplaySwitchGeneration = 0;
    context.vrmSelectionLoad = null;
    context.mmdMotionSelection ??= null;
    context.isVrmUploadPreview = () => false;
    context.characterLoading = false;
    context.linkedTarget = null;
    vm.runInNewContext(bridge.slice(resolveRole, bridge.indexOf('\n}', resolveRole) + 2)
        + '\n' + bridge.slice(snapshot, bridge.indexOf('\n}', check) + 2)
        + '\n' + source.slice(roleState, source.indexOf('let live2dModelLoadGeneration', roleState))
        + '\n' + source.slice(getRole, source.indexOf('\n    }', getRole) + 6)
        + '\n' + source.slice(binding, source.indexOf('\n    }', binding) + 6)
        + '\n' + source.slice(handler, source.indexOf('\n    });', handler) + 8)
        + '\n' + source.slice(exit, source.indexOf('\n    }', exit) + 6), context);
}

function captureModelReloads(context) {
    const reloads = [];
    Object.assign(context, {
        isFullscreen: () => false, isModelManagerPopupWindow: () => true,
        notifyCardMakerFallbackOwnerClosing() {}, isModelManagerSettingsWaiting: () => false,
        sendMessageToMainPage(type, data) { reloads.push([type, data.lanlan_name]); }
    });
    const events = new EventTarget();
    context.window.opener = {};
    context.window.addEventListener = events.addEventListener.bind(events);
    const unload = () => {
        events.dispatchEvent(new Event('beforeunload', { cancelable: true }));
        events.dispatchEvent(new Event('pagehide'));
    };
    vm.runInNewContext(fs.readFileSync(path.join(projectRoot, 'static/js/model_manager/window-lifecycle.js'), 'utf8'), context);
    return { reloads, unload };
}

for (const switchAt of ['position', 'character', 'restore', 'failed position', 'other window changes role', 'never',
    'role changed before click', 'named URL', 'lookup failed', 'empty role', 'stalled role body', 'stalled error body',
    'stalled binding body',
    'settings during PUT', 'VRM during PUT', 'MMD during PUT']) {
    test(`manual Live2D save binds only its original preview (switch at ${switchAt})`, async () => {
        const writes = [];
        const stalledBinding = switchAt === 'stalled binding body';
        const stalledBody = stalledBinding || switchAt === 'stalled role body' || switchAt === 'stalled error body';
        const missingRole = !stalledBinding && (stalledBody || ['lookup failed', 'empty role'].includes(switchAt));
        const changedDuringPut = switchAt.endsWith('during PUT');
        const cached = missingRole || ['role changed before click', 'named URL'].includes(switchAt);
        const switched = ['position', 'character', 'restore', 'failed position'].includes(switchAt);
        const positionSaved = switchAt !== 'failed position';
        let role = cached ? 'another' : 'original';
        let pageConfig;
        let lookups = 0;
        let remembered, restoredFor;
        const positions = [];
        const notifications = [];
        const messages = [];
        let save, cleared = false, offered = false;
        const preview = name => `/workshop/42/${name}.model3.json`;
        const changePreview = () => {
            context.currentModelInfo = { name: 'B', path: preview('B') };
            context.live2dModelLoadGeneration++;
            context.window.live2dManager._lastLoadedModelPath = preview('B');
        };
        const motion = { value: 'idle' };
        const context = {
            console: testConsole, URLSearchParams,
            document: { getElementById: id => id === 'motion-select' ? motion : id.endsWith('-light-slider') ? { value: '1' } : null },
            window: {
                location: { search: switchAt === 'named URL' || stalledBinding ? '?lanlan_name=original' : '' },
                _modelManagerCharacterName: cached ? 'original' : '',
                _modelManagerParameterEditedSinceSave: switchAt !== 'restore',
                live2dManager: {
                    _lastLoadedModelPath: preview('A'),
                    async saveUserPreferences(path) {
                        positions.push(path);
                        if (switchAt === 'position' || !positionSaved) changePreview();
                        if (switchAt === 'other window changes role') role = 'another';
                        return positionSaved;
                    }
                }
            },
            savePositionBtn: { addEventListener(_, callback) { save = callback; } },
            currentModelType: 'live2d', currentLive3dSubType: '', currentModelFiles: {},
            currentModelInfo: { name: 'A', path: preview('A') }, live2dModel: createModel(),
            live2dModelLoadGeneration: 1, live2dPreviewStillCurrent: gen => context.live2dModelLoadGeneration === gen,
            live2DPreferencePath: info => info.path,
            rememberModelManagerCharacterNameFallback(name) { remembered = name; },
            async restorePendingParameterEditorSaveState() {
                restoredFor = remembered;
                if (switchAt === 'restore') changePreview();
                return true;
            },
            RequestHelper: { async fetchJson(url, init) {
                if (url === '/api/config/page_config') {
                    lookups++;
                    if (pageConfig) return pageConfig;
                    if (switchAt === 'character') changePreview();
                    return { success: switchAt !== 'lookup failed', lanlan_name: switchAt === 'empty role' ? '' : role };
                }
                writes.push([url, JSON.parse(init.body).live2d]);
                if (switchAt === 'settings during PUT') {
                    motion.value = 'wave';
                } else if (changedDuringPut) {
                    context.currentModelType = 'live3d';
                    context.currentLive3dSubType = switchAt.startsWith('MMD') ? 'mmd' : 'vrm';
                }
                return { success: true };
            } },
            createModelSaveResult: (status, message, details) => ({ status, message, details }),
            t: key => key, showStatus() {}, showModelManagerToast(key) { messages.push(key); },
            notifyModelManagerCardSaved(name) { notifications.push(name); },
            clearPendingParameterEditorSaveState() { cleared = true; },
            async offerCardFaceAfterModelSave() { offered = true; }
        };
        let deadline, timeoutKey;
        if (stalledBody) {
            const helper = fs.readFileSync(path.join(projectRoot, 'static/js/model_manager/path-request-fullscreen.js'), 'utf8');
            Object.assign(context, {
                AbortController,
                modelManagerText(key) { timeoutKey = key; return key; },
                setTimeout(fn, ms) { deadline = { fn, ms }; return deadline; },
                clearTimeout() { deadline = null; },
                async fetch(url, { signal, method }) {
                    lookups++;
                    if (stalledBinding) writes.push([url, method]);
                    const ok = switchAt !== 'stalled error body';
                    return { ok, status: ok ? 200 : 500, headers: { get: () => 'application/json' }, json: () =>
                        new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason))) };
                }
            });
            vm.runInNewContext(helper.slice(helper.indexOf('const RequestHelper ='), helper.indexOf('// 全屏控制函数')), context);
        }
        installModelSaveHandler(context);
        const saving = save();
        if (stalledBody) {
            await new Promise(resolve => setImmediate(resolve));
            assert.deepEqual(positions, [preview('A')]);
            assert.equal(context.window._modelManagerHasSaved, true);
            assert.equal(deadline?.ms, 10000);
            deadline.fn();
        }
        await saving;
        if (stalledBody) {
            assert.equal(timeoutKey, 'modelManager.requestTimedOut');
            assert.equal(deadline, null);
        }
        if (stalledBinding) {
            assert.deepEqual(writes, [['/api/characters/catgirl/l2d/original', 'PUT']]);
            assert.equal(messages.at(-1), 'live2d.positionSavedModelUnconfirmed');
            assert.equal(context.window._modelManagerReloadCharacterName, 'original');
            assert.equal(cleared || offered || Boolean(context.window._savedModelSnapshot), false);
            return;
        }
        const saved = !missingRole && !switched;
        const target = switchAt === 'role changed before click' ? 'another' : 'original';
        assert.deepEqual(writes, saved ? [[`/api/characters/catgirl/l2d/${target}`, preview('A')]] : []);
        assert.equal(lookups, switchAt === 'named URL' ? 0 : 1);
        assert.equal(Boolean(context.window._modelManagerHasSaved), positionSaved);
        if (saved) {
            assert.deepEqual(notifications, [target]);
            assert.equal(context.window._modelManagerCharacterName, target);
            assert.equal(remembered, target);
            assert.equal(await context.resolveModelManagerCharacterName(), target);
        }
        if (switchAt === 'role changed before click') assert.equal(restoredFor, target);
        if (missingRole || switched) {
            assert.deepEqual(positions, [preview('A')]);
            assert.equal(messages.at(-1), positionSaved ? 'live2d.positionSavedModelFailed' : 'live2d.saveFailedGeneral');
            assert.deepEqual(notifications, []);
        }
        if (missingRole) {
            assert.equal(context.window._modelManagerCharacterName, 'original');
            assert.equal(remembered, undefined);
        }
        const { reloads, unload } = captureModelReloads(context);
        unload();
        assert.deepEqual(reloads, positionSaved && !missingRole ? [['reload_model', target]] : []);
        reloads.length = 0;
        if (missingRole) {
            context.pageConfig = { success: true, lanlan_name: 'retried', model_type: 'live2d', model_path: preview('B') };
            vm.runInNewContext('RequestHelper.fetchJson = async () => pageConfig', context);
            await context.prepareModelManagerExit();
            assert.deepEqual(reloads, []);
            context.pageConfig.model_path = preview('A');
        }
        await context.prepareModelManagerExit();
        assert.deepEqual(reloads, positionSaved ? [['reload_model', missingRole ? 'retried' : target]] : []);
        if (switchAt === 'never') {
            // 已有确认目标后再保存另一条路径，角色查询失败时只写位置。
            changePreview();
            pageConfig = { success: false };
            await save();
            assert.deepEqual(positions, [preview('A'), preview('B')]);
            assert.equal(messages.at(-1), 'live2d.positionSavedModelFailed');
            assert.deepEqual(notifications, [target]);
            assert.equal(writes.length, 1);
            reloads.length = 0;
            unload();
            assert.equal(lookups, 2);
            await context.prepareModelManagerExit();
            assert.deepEqual(reloads, [['reload_model', target], ['reload_model', target]]);
            pageConfig = { success: true, lanlan_name: 'new target', model_type: 'live2d', model_path: preview('A') };
            await context.prepareModelManagerExit();
            assert.deepEqual(reloads.at(-1), ['reload_model', target]);
            pageConfig.model_path = preview('B');
            await context.prepareModelManagerExit();
            assert.deepEqual(reloads.at(-1), ['reload_model', 'new target']);
            assert.deepEqual(notifications, [target]);
            assert.equal(writes.length, 1);
            pageConfig = null;
            role = 'next save';
            await save();
            await context.prepareModelManagerExit();
            assert.deepEqual(reloads.at(-1), ['reload_model', role]);
        }
        assert.equal(cleared, saved && !changedDuringPut);
        assert.equal(offered, saved && !changedDuringPut);
        assert.equal(Boolean(context.window._savedModelSnapshot), saved && !changedDuringPut);
        assert.equal(context.savePositionBtn.disabled, undefined);
    });
}

test('late PNGTuber binding readback cannot replace a newer confirmed reload recipient', async () => {
    const idle = '/user_pngtuber/idle.png';
    const requests = [];
    let save, finishReadback;
    const context = {
        console: testConsole, URLSearchParams, document: { getElementById: () => null },
        window: { location: { search: '?lanlan_name=A%26B' }, _modelManagerParameterEditedSinceSave: true },
        savePositionBtn: { addEventListener(_, fn) { save = fn; } },
        currentModelType: 'pngtuber', currentLive3dSubType: '', live2dModelLoadGeneration: 0,
        currentModelInfo: { name: 'preview', pngtuber: { idle_image: idle } }, modelSelect: null,
        optionalPNGTuberSelectionReadyToSave: () => true, mergePNGTuberConfigForSave: (_, config) => config,
        RequestHelper: { async fetchJson(url, init) {
            requests.push(url);
            if (init?.method === 'PUT') {
                if (requests.length === 1) throw Object.assign(new Error('offline'), { writeUnconfirmed: true });
                return { success: true };
            }
            return new Promise(resolve => { finishReadback = resolve; });
        } },
        createModelSaveResult: (status, message, details) => ({ status, message, details }),
        t: key => key, showStatus() {}, showModelManagerToast() {}, notifyModelManagerCardSaved() {},
        clearPendingParameterEditorSaveState() {}, async offerCardFaceAfterModelSave() {}
    };
    installModelSaveHandler(context);
    const { reloads, unload } = captureModelReloads(context);
    await save();
    assert.deepEqual(requests, ['/api/characters/catgirl/l2d/A%26B', '/api/config/page_config?lanlan_name=A%26B']);
    context.window.location.search = '?lanlan_name=C';
    await save();
    assert.equal(requests.at(-1), '/api/characters/catgirl/l2d/C');
    finishReadback({ success: true, lanlan_name: 'A&B', model_type: 'pngtuber', model_path: idle });
    await new Promise(resolve => setImmediate(resolve));
    unload();
    await context.prepareModelManagerExit();
    assert.deepEqual(reloads, [['reload_model', 'C'], ['reload_model', 'C']]);
});

for (const kind of ['vrm', 'mmd']) {
    const stages = ['never', 'role', 'PUT', 'reselect', 'programmatic', 'edit after send', 'edit before send', 'edit back',
        'settings rejected', 'empty response', 'binding timeout', 'binding timeout committed',
        'binding timeout offline', 'binding timeout other type', 'binding timeout other role', 'settings timeout'];
    if (kind === 'mmd') stages.push('settings load');
    for (const stage of stages) {
        test(`manual ${kind} save only reads settings for its own preview (switch at ${stage})`, async () => {
            const model = kind === 'vrm' ? '/user_vrm/a b.vrm' : '/user_mmd/a%20b.pmx';
            const bindingTimeout = stage.startsWith('binding timeout');
            const readbacks = [];
            let cardNotifications = 0;
            const writes = [];
            const messages = [];
            const slider = { value: '1' };
            const sliderId = kind === 'vrm' ? 'ambient-light-slider' : 'mmd-ambient-intensity-slider';
            let save, result, submitted, promptedFor, cleared = false;
            const change = () => {
                if (stage !== 'programmatic') context.userModelSelectionGeneration++;
                if (stage !== 'reselect') context.currentLive3dSubType = kind === 'vrm' ? 'mmd' : 'vrm';
                if (stage === 'programmatic') context.document.getElementById = () => null;
            };
            const context = {
                console: testConsole, URLSearchParams,
                document: { getElementById: id => id === sliderId ? slider : id.endsWith('-light-slider') ? { value: '1' } : null },
                window: { location: { search: '' }, _modelManagerParameterEditedSinceSave: true,
                    _modelManagerCharacterName: stage === 'never' ? 'previous' : '',
                    _modelManagerModelChangedSinceSave: stage === 'never' },
                restorePendingParameterEditorSaveState: async () => false,
                savePositionBtn: { addEventListener(_, fn) { save = fn; } },
                currentModelType: 'live3d', currentLive3dSubType: kind, live2dModelLoadGeneration: 0,
                currentModelInfo: { path: model, type: kind },
                vrmLightingOwner: { name: 'original', uid: null },
                mmdIdleOwner: null, mmdMotionSelection: null,
                vrmModelSelect: { value: model, options: [] }, vrmAnimationSelect: null, mmdAnimationSelect: null,
                getSelectedIdleAnimations: () => [], localStorage: { getItem: () => null },
                getMmdSettingsUid: () => null,
                retryMmdSettingsForSave: async () => {},
                collectMmdSettings: () => ({ lighting: { ambientIntensity: Number(slider.value) } }),
                _mmdSettingsLoadPromise: stage === 'settings load' ? { then(resolve) { change(); resolve(); } } : null,
                RequestHelper: { async fetchJson(url, init) {
                    if (url === '/api/config/page_config') {
                        if (stage === 'role') change();
                        return { success: true, lanlan_name: 'original' };
                    }
                    if (url.startsWith('/api/config/page_config?') && !init?.method) {
                        readbacks.push(url);
                        if (stage === 'binding timeout offline' && readbacks.length === 1) throw new Error('offline');
                        return {
                            success: true, lanlan_name: stage === 'binding timeout other role' ? 'elsewhere' : 'original',
                            model_type: 'live3d', live3d_sub_type: stage === 'binding timeout other type' ? 'other' : kind,
                            model_path: stage === 'binding timeout' ? '/old' : model.replace(' ', '%20')
                        };
                    }
                    writes.push(url);
                    if (bindingTimeout && writes.length === 1) {
                        change();
                        throw Object.assign(new Error('timeout'), { writeUnconfirmed: true });
                    }
                    if (stage === 'settings timeout' && writes.length === 2) {
                        throw Object.assign(new Error('timeout'), { writeUnconfirmed: true });
                    }
                    if (writes.length === 1 && ['PUT', 'programmatic', 'reselect'].includes(stage)) change();
                    if (writes.length === 1 && ['edit before send', 'edit back'].includes(stage)) {
                        slider.value = '2';
                        context.window.hasUnsavedChanges = true;
                    }
                    if (writes.length === 2) {
                        if (stage === 'settings rejected') return { success: false };
                        if (stage === 'empty response') return null;
                        const lighting = JSON.parse(init.body).lighting;
                        submitted = lighting.ambient ?? lighting.ambientIntensity;
                        if (stage === 'edit after send' || stage === 'edit back') {
                            slider.value = stage === 'edit back' ? '1' : '3';
                            context.window.hasUnsavedChanges = true;
                        }
                    }
                    return { success: true };
                } },
                createModelSaveResult(status, message, details) {
                    result = { status, message, details };
                    return result;
                },
                t: key => key, showStatus() {}, notifyModelManagerCardSaved() { cardNotifications++; },
                showModelManagerToast(key, _, level) { messages.push([key, level]); },
                clearPendingParameterEditorSaveState() { cleared = true; },
                async offerCardFaceAfterModelSave({saveContext}) { promptedFor = saveContext.characterName; }
            };
            installModelSaveHandler(context);
            const { reloads, unload } = captureModelReloads(context);
            await save();
            if (bindingTimeout) await new Promise(resolve => setImmediate(resolve));
            const expected = stage === 'role' ? [] : ['/api/characters/catgirl/l2d/original'];
            const success = stage === 'never' || stage.startsWith('edit ');
            const failed = stage === 'settings rejected' || stage === 'empty response';
            if (success || failed || stage === 'settings timeout') {
                expected.push('/api/characters/catgirl/original/' + (kind === 'vrm' ? 'lighting' : 'mmd_settings'));
            }
            assert.deepEqual(writes, expected);
            const unbound = stage === 'role' || bindingTimeout;
            const matched = stage === 'binding timeout committed';
            assert.equal(context.window._modelManagerReloadCharacterName, unbound && !matched ? undefined : 'original');
            if (bindingTimeout) {
                assert.deepEqual(readbacks, ['/api/config/page_config?lanlan_name=original']);
                assert.equal(Boolean(context.window._modelManagerHasSaved), false);
                assert.equal(context.window._savedModelSnapshot, undefined);
                assert.equal(cardNotifications, 0);
                unload();
                assert.deepEqual(reloads, matched ? [['reload_model', 'original']] : []);
                reloads.length = 0;
                await context.prepareModelManagerExit();
                assert.deepEqual(reloads, matched || stage === 'binding timeout offline' ? [['reload_model', 'original']] : []);
                assert.deepEqual(writes, expected);
            }
            if (success) {
                if (stage === 'never') assert.equal(promptedFor, 'original');
                assert.equal(result.details.settingsSkipped, false);
                assert.equal(messages.at(-1)[1], 'success');
                assert.equal(submitted, ['edit before send', 'edit back'].includes(stage) ? 2 : 1);
                const dirty = String(submitted) !== slider.value;
                assert.equal(context.window.hasUnsavedChanges, dirty);
                assert.equal(cleared, !dirty);
                const key = kind === 'vrm' ? 'ambient' : 'mmdAmbientIntensity';
                assert.equal(context.window._savedModelSnapshot?.[key], String(submitted));
            } else if (stage === 'role') {
                assert.equal(messages.at(-1)[1], 'error');
            } else if (bindingTimeout || stage === 'settings timeout') {
                assert.equal(result.status, unbound ? 'unconfirmed' : 'partial');
                if (!unbound) {
                    assert.equal(result.details.settingsUnconfirmed, true);
                    assert.equal(result.details.lightingFailed || result.details.mmdSettingsFailed, false);
                }
                const key = unbound ? 'live2d.modelSaveUnconfirmed' : 'live2d.modelSavedSettingsUnconfirmed';
                assert.deepEqual(messages.at(-1), [key, 'warning']);
                assert.equal(cleared, false);
            } else {
                assert.equal(result.status, 'partial');
                assert.equal(result.details.modelSaved, true);
                assert.equal(result.details.settingsSkipped, !failed);
                assert.equal(result.details.lightingFailed, failed && kind === 'vrm');
                assert.equal(result.details.mmdSettingsFailed, failed && kind === 'mmd');
                const failure = kind === 'vrm' ? 'live2d.modelSavedLightingFailed' : 'live2d.modelSavedMmdSettingsFailed';
                assert.deepEqual(messages.at(-1), [failed ? failure : 'live2d.modelSavedSettingsSkipped', 'warning']);
                assert.equal(cleared, false);
            }
            assert.equal(Boolean(context.window._savedModelSnapshot), success);
        });
    }
}

test('parameter drafts submit immediately across editors even when an earlier response is delayed', async () => {
    const writes = [];
    let finishFirst;
    const fetch = async (_, request) => {
        const draft = JSON.parse(request.body);
        writes.push(draft.parameters.ParamAngleX);
        assert.equal(draft.parameters_mode, 'replace');
        if (writes.length === 1) await new Promise(resolve => { finishFirst = resolve; });
        return { json: async () => ({ success: true }) };
    };
    const firstEditor = createPositionSaveHarness(fetch).manager;
    const secondEditor = createPositionSaveHarness(fetch).manager;
    const save = (editor, x) => editor.saveUserPreferences(editor._lastLoadedModelPath,
        { x: 700, y: 480 }, editor.currentModel.scale, { ParamAngleX: x }, null, null, 'replace');
    const first = save(firstEditor, 1);
    await new Promise(resolve => setImmediate(resolve));
    const second = save(firstEditor, 2);
    const latest = save(secondEditor, 3);
    await latest;
    finishFirst();
    assert.deepEqual(await Promise.all([first, second]), [true, true]);
    assert.deepEqual(writes, [1, 2, 3]);
});

for (const kind of ['parameter replacement', 'manual position save']) {
    test(`${kind} waits for a slow success without the automatic save timeout`, async () => {
        let finish;
        const timers = new Set();
        const { manager } = createPositionSaveHarness(async (_, request) => ({
            json: () => new Promise((resolve, reject) => {
                request.signal?.addEventListener('abort', () => reject(request.signal.reason));
                finish = () => resolve({ success: true });
            })
        }), {
            setTimeout(fn) { timers.add(fn); return fn; },
            clearTimeout(fn) { timers.delete(fn); }
        });
        const saving = manager.saveUserPreferences(manager._lastLoadedModelPath,
            { x: 700, y: 480 }, manager.currentModel.scale, kind === 'parameter replacement' ? {} : undefined,
            null, null, 'replace');
        await new Promise(resolve => setImmediate(resolve));
        for (const expire of timers) expire();
        finish();
        assert.equal(await saving, true);
    });
}

function createLayoutWindows({ editorSuccess = true, delayEditor = false, clock } = {}) {
    const data = new Map();
    const storage = {
        getItem: key => data.get(key) ?? null,
        setItem: (key, value) => data.set(key, String(value)),
        removeItem: key => data.delete(key)
    };
    const writes = [];
    let resumeHome, resumeEditor;
    const home = createPositionSaveHarness(async (_, request) => {
        writes.push(JSON.parse(request.body).position.x);
        if (writes.length === 1) await new Promise(resolve => { resumeHome = resolve; });
        return { json: async () => ({ success: true }) };
    }, undefined, clock);
    const editor = createPositionSaveHarness(async (_, request) => {
        writes.push(JSON.parse(request.body).position.x);
        if (delayEditor) await new Promise(resolve => { resumeEditor = resolve; });
        return { json: async () => ({ success: editorSuccess }) };
    }, undefined, clock);
    home.coreWindow.localStorage = editor.coreWindow.localStorage = storage;
    const path = home.manager._lastLoadedModelPath;
    const saveEditor = (modelPath = path) => editor.manager.saveUserPreferences(
        modelPath, { x: 800, y: 400 }, { x: 1, y: 1 }, {}, null, null, 'replace'
    );
    return { ...home, editor, saveEditor, writes, finishHome: () => resumeHome(), finishEditor: () => resumeEditor() };
}

for (const scenario of ['drag', 'reset', 'cancelled request', 'superseded', 'viewer', 'cached']) {
    test(`pagehide sends only the last unsent layout when leaving the page: ${scenario}`, async () => {
        const requests = [];
        const events = new EventTarget();
        let release, cancel, resumeQueue;
        const { manager, coreWindow } = createPositionSaveHarness(async (_, request) => {
            requests.push([JSON.parse(request.body).position.x, Boolean(request.keepalive)]);
            if (requests.length === 1) await new Promise((resolve, reject) => { release = resolve; cancel = reject; });
            return { json: async () => ({ success: true }) };
        }, {
            setTimeout(callback, ms) {
                if (ms === 0) resumeQueue = callback;
                else return setTimeout(callback, ms);
            },
            clearTimeout
        });
        coreWindow.addEventListener = events.addEventListener.bind(events);
        coreWindow.removeEventListener = events.removeEventListener.bind(events);
        await manager._savePositionAfterInteraction();
        manager.currentModel.x = 900;
        await manager._savePositionAfterInteraction();
        const reset = manager.resetModelPosition();
        if (scenario === 'drag') {
            manager.currentModel.x = 720;
            await manager._savePositionAfterInteraction();
        }
        if (scenario === 'superseded') await manager._beginLive2DLayoutWrite(manager._lastLoadedModelPath).confirm();
        coreWindow.isViewerMode = scenario === 'viewer';
        const hide = () => events.dispatchEvent(Object.assign(new Event('pagehide'), { persisted: scenario === 'cached' }));
        if (scenario === 'cancelled request') {
            cancel(new TypeError('Failed to fetch'));
            await new Promise(resolve => setImmediate(resolve));
            assert.deepEqual(requests, [[1556, false]]);
        }
        hide();
        const expected = [[1556, false]];
        if (['drag', 'reset', 'cancelled request'].includes(scenario)) expected.push([scenario === 'drag' ? 720 : 500, true]);
        assert.deepEqual(requests, expected);
        resumeQueue?.();
        release();
        await reset;
        await new Promise(resolve => setImmediate(resolve));
        hide();
        if (scenario === 'cached') expected.push([900, false], [500, false]);
        assert.deepEqual(requests, expected);
    });
}

for (const scenario of ['wheel', 'queued', 'manual', 'reset', 'new model', 'switch', 'viewer', 'cached', 'superseded']) {
    test(`pagehide saves the last valid wheel snapshot during debounce: ${scenario}`, async () => {
        const writes = [];
        const events = new EventTarget();
        let release, runTimer;
        const { manager, coreWindow } = createPositionSaveHarness(async (_, request) => {
            const body = JSON.parse(request.body);
            writes.push([body.position.x, body.scale.x, Boolean(request.keepalive)]);
            if (body.position.x === 1556) await new Promise(resolve => { release = resolve; });
            return { json: async () => ({ success: true }) };
        });
        const interaction = createHarness({ timers: {
            setTimeout(fn) { runTimer = fn; return fn; }, clearTimeout() { runTimer = null; }
        } });
        manager._debouncedSnapCheck = interaction.Live2DManager.prototype._debouncedSnapCheck;
        manager._checkAndPerformSnap = async () => false;
        coreWindow.addEventListener = events.addEventListener.bind(events);
        coreWindow.removeEventListener = events.removeEventListener.bind(events);
        const expected = [];
        if (scenario === 'queued') {
            await manager._savePositionAfterInteraction();
            manager.currentModel.x = 900;
            await manager._savePositionAfterInteraction();
            expected.push([1556, 1, false]);
        }
        manager.currentModel.x = 720;
        manager.currentModel.scale.set(1.2);
        manager._debouncedSnapCheck();
        manager.currentModel.x = 680;
        manager.currentModel.scale.set(1.3);
        manager._debouncedSnapCheck();
        if (scenario !== 'cached') {
            manager.currentModel.x = 150;
            manager.currentModel.scale.set(0.5);
        }
        if (scenario === 'new model') manager.currentModel = createModel();
        if (scenario === 'switch') manager._live2DModelCoordinateScreenOrigin = { x: 1000, y: 0 };
        if (scenario === 'viewer') coreWindow.isViewerMode = true;
        if (scenario === 'superseded') await manager._beginLive2DLayoutWrite(manager._lastLoadedModelPath).confirm();
        if (scenario === 'reset') {
            await manager.resetModelPosition();
            expected.push([500, manager.currentModel.scale.x, false]);
        }
        if (scenario === 'manual') {
            await manager.saveUserPreferences(manager._lastLoadedModelPath, { x: 600, y: 400 }, { x: 1, y: 1 });
            expected.push([600, 1, false]);
        }
        events.dispatchEvent(Object.assign(new Event('pagehide'), { persisted: scenario === 'cached' }));
        if (scenario === 'wheel' || scenario === 'queued') expected.push([680, 1.3, true]);
        assert.deepEqual(writes, expected);
        release?.();
        if (scenario === 'cached') {
            await runTimer();
            expected.push([680, 1.3, false]);
        }
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(writes, expected);
    });
}

for (const persisted of [false, true]) {
    test(`pagehide during release snap lookup preserves the wheel zoom (persisted=${persisted})`, async () => {
        const events = new EventTarget();
        const writes = [];
        const { manager, coreWindow } = createPositionSaveHarness(async (_, request) => {
            const { position, scale } = JSON.parse(request.body);
            writes.push([position.x, scale.x, Boolean(request.keepalive)]);
            return { json: async () => ({ success: true }) };
        });
        coreWindow.addEventListener = events.addEventListener.bind(events);
        coreWindow.removeEventListener = events.removeEventListener.bind(events);
        const { Live2DManager } = createHarness({ stealthModeEnabled: false });
        for (const method of ['_debouncedSnapCheck', '_settleLive2DDragTerminal', '_checkAndPerformSnap']) {
            manager[method] = Live2DManager.prototype[method];
        }
        let finishLookup;
        manager._checkAndSwitchDisplay = async () => false;
        manager._checkSnapRequired = () => new Promise(resolve => { finishLookup = resolve; });
        manager._isModelReadyForInteraction = true;
        manager._live2DWheelZoomGeneration = 1;
        manager.currentModel.x = 320;
        manager.currentModel.scale.set(1.08);
        manager._debouncedSnapCheck();
        manager.currentModel.x = 330;
        const settling = manager._settleLive2DDragTerminal(manager.currentModel, { wheelZoomGeneration: 1 });
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(typeof finishLookup, 'function');
        assert.equal(manager._snapCheckTimer, null);
        events.dispatchEvent(Object.assign(new Event('pagehide'), { persisted }));
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(writes, persisted ? [] : [[320, 1.08, true]]);
        finishLookup(null);
        await settling;
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(writes, persisted ? [[330, 1.08, false]] : [[320, 1.08, true]]);
    });
}

for (const scenario of ['only lookup', 'queued', 'newer cancelled', 'reset', 'manual', 'new model',
    'destroyed', 'viewer', 'new path', 'superseded', 'cached']) {
    test(`pagehide checks pending display queries before saving the final layout: ${scenario}`, async () => {
        const requests = [];
        const events = new EventTarget();
        let release;
        const { manager, coreWindow, window } = createPositionSaveHarness(async (_, request) => {
            const body = JSON.parse(request.body);
            requests.push([body.position.x, Boolean(request.keepalive), body.viewport?.width, body.display?.screenX]);
            if (body.position.x === 1556) await new Promise(resolve => { release = resolve; });
            return { json: async () => ({ success: true }) };
        });
        coreWindow.addEventListener = events.addEventListener.bind(events);
        coreWindow.removeEventListener = events.removeEventListener.bind(events);
        const expected = [];
        if (['queued', 'manual', 'reset'].includes(scenario)) {
            await manager._savePositionAfterInteraction();
            manager.currentModel.x = 900;
            await manager._savePositionAfterInteraction();
            expected.push([1556, false, 1000, undefined]);
        }
        const lookups = [];
        window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => lookups.push(resolve)) };
        manager.currentModel.x = 720;
        const waiting = [manager._savePositionAfterInteraction()];
        let current = true;
        manager.currentModel.x = 650;
        waiting.push(manager._savePositionAfterInteraction({ isCurrentSettlement: () => current }));
        await new Promise(resolve => setImmediate(resolve));
        manager.currentModel.x = 300;
        if (scenario === 'newer cancelled') current = false;
        if (scenario === 'new model') manager.currentModel = createModel();
        if (scenario === 'destroyed') manager.currentModel.destroyed = true;
        if (scenario === 'viewer') coreWindow.isViewerMode = window.isViewerMode = true;
        if (scenario === 'new path') manager._lastLoadedModelPath = 'another.model3.json';
        if (scenario === 'reset') waiting.push(manager.resetModelPosition());
        if (scenario === 'manual') waiting.push(manager.saveUserPreferences(manager._lastLoadedModelPath,
            { x: 600, y: 400 }, manager.currentModel.scale));
        if (scenario === 'superseded') await manager._beginLive2DLayoutWrite(manager._lastLoadedModelPath).confirm();
        events.dispatchEvent(Object.assign(new Event('pagehide'), { persisted: scenario === 'cached' }));
        if (scenario === 'manual') expected.push([600, true, undefined, undefined]);
        if (scenario === 'reset') expected.push([500, true, 1000, undefined]);
        if (scenario === 'newer cancelled') expected.push([720, true, 1000, undefined]);
        if (['only lookup', 'queued'].includes(scenario)) expected.push([650, true, 1000, undefined]);
        assert.deepEqual(requests, expected);
        for (const finish of lookups.reverse()) finish({ screenX: 1920, screenY: 0 });
        release?.();
        await Promise.all(waiting);
        await new Promise(resolve => setImmediate(resolve));
        if (scenario === 'cached') expected.push([650, false, 1000, 1920]);
        assert.deepEqual(requests, expected);
        assert.equal(manager._live2DPositionLookups.size, 0);
    });
}

test('display fallback ignores unsettled coordinates and a display switch in progress', async () => {
    const harness = createHarness({
        currentDisplay: { id: 'b', bounds: { x: -1000, y: 0, width: 1000, height: 800 } },
        snapshotSettledSequence: [false, true]
    });
    const manager = new harness.Live2DManager();
    await harness.refreshLive2DPeekDisplayContext(true);
    assert.equal(manager._getSettledLive2DDisplay(), null);
    await harness.refreshLive2DPeekDisplayContext(true);
    manager._pendingDisplaySwitch = true;
    assert.equal(manager._getSettledLive2DDisplay(), null);
    manager._pendingDisplaySwitch = false;
    assert.deepEqual({ ...manager._getSettledLive2DDisplay() }, { screenX: -1000, screenY: 0 });
});

for (const takeover of ['none', 'drag', 'wheel', 'model', 'newer save']) {
    test(`reset during a screen move respects the final window origin and any newer input: ${takeover}`, async () => {
        const first = { id: 'a', bounds: { x: 0, y: 0, width: 1000, height: 800 } };
        const second = { id: 'b', bounds: { x: 1000, y: 0, width: 1000, height: 800 } };
        const currentDisplay = { ...first };
        const desktop = createHarness({ currentDisplay });
        const writes = [];
        const { manager } = createPositionSaveHarness(async (_, request) => {
            writes.push(JSON.parse(request.body));
            return { json: async () => ({ success: true }) };
        });
        const model = manager.currentModel;
        const screen = desktop.window.electronScreen;
        manager._getSettledLive2DDisplay = desktop.Live2DManager.prototype._getSettledLive2DDisplay;
        manager.getModelDrawableScreenRects = desktop.Live2DManager.prototype.getModelDrawableScreenRects;
        manager._live2DDragGeneration = 1;
        screen.getAllDisplays = async () => [first, second];
        let finish;
        screen.moveWindowToDisplay = () => new Promise(resolve => { finish = resolve; });
        const switching = desktop.Live2DManager.prototype._checkAndSwitchDisplay.call(manager, model, {
            releaseScreenPoint: { x: 1100, y: 150 },
            isCurrentSettlement: () => manager.currentModel === model && manager._live2DDragGeneration === 1
        });
        await new Promise(resolve => setImmediate(resolve));
        const reset = manager.resetModelPosition();
        if (takeover === 'drag') manager._live2DDragGeneration++;
        if (takeover === 'wheel') manager._live2DWheelZoomGeneration = 1;
        if (takeover === 'model') manager.currentModel = createModel({ x: 230 });
        if (takeover === 'newer save') await manager._beginLive2DLayoutWrite(manager._lastLoadedModelPath).confirm();
        Object.assign(currentDisplay, second, { screenX: 1000, screenY: 0 });
        finish({ success: true, windowBounds: second.bounds });
        await new Promise(resolve => setImmediate(resolve));
        if (desktop.rafQueue.length) flushNextFrame(desktop, 16);
        await Promise.all([switching, reset]);
        if (takeover === 'none') {
            assert.deepEqual([model.x, model.y], [500, 400]);
            assert.equal(writes.length, 1);
            assert.deepEqual(writes[0].position, { x: 500, y: 400 });
            assert.deepEqual(writes[0].display, { screenX: 1000, screenY: 0 });
        } else {
            assert.deepEqual(writes, []);
            assert.equal(manager.currentModel.x, takeover === 'model' ? 230 : 556);
        }
    });
}

for (const scenario of ['exit', 'queued', 'cached', 'drag', 'wheel', 'model', 'path', 'viewer', 'newer save']) {
    test(`pagehide while a reset waits for the host to move the window: ${scenario}`, async () => {
        const events = new EventTarget();
        const writes = [];
        let finishMove, finishWrite;
        const { manager, coreWindow } = createPositionSaveHarness(async (_, request) => {
            const { position, scale, viewport, display } = JSON.parse(request.body);
            writes.push([position.x, position.y, scale.x, viewport.width, display?.screenX, Boolean(request.keepalive)]);
            if (position.x === 1556) await new Promise(resolve => { finishWrite = resolve; });
            return { json: async () => ({ success: true }) };
        });
        coreWindow.addEventListener = events.addEventListener.bind(events);
        coreWindow.removeEventListener = events.removeEventListener.bind(events);
        const expected = [];
        if (scenario === 'queued') {
            await manager._savePositionAfterInteraction();
            manager.currentModel.x = 700;
            await manager._savePositionAfterInteraction();
            expected.push([1556, 120, 1, 1000, undefined, false]);
        }
        manager._pendingDisplaySwitch = true;
        manager._live2DDisplaySwitchIdlePromise = new Promise(resolve => { finishMove = resolve; });
        manager._getSettledLive2DDisplay = () => manager._pendingDisplaySwitch ? null : { screenX: 1000, screenY: 0 };
        const reset = manager.resetModelPosition();
        assert.deepEqual(writes, expected);
        if (scenario === 'drag') manager._live2DDragGeneration = 2;
        if (scenario === 'wheel') manager._live2DWheelZoomGeneration = 2;
        if (scenario === 'model') manager.currentModel = createModel();
        if (scenario === 'path') manager._lastLoadedModelPath = 'other.model3.json';
        if (scenario === 'viewer') coreWindow.isViewerMode = true;
        if (scenario === 'newer save') await manager._beginLive2DLayoutWrite(manager._lastLoadedModelPath).confirm();
        events.dispatchEvent(Object.assign(new Event('pagehide'), { persisted: scenario === 'cached' }));
        const scale = 600 / 7000;
        if (scenario === 'exit' || scenario === 'queued') expected.push([500, 400, scale, 1000, undefined, true]);
        assert.deepEqual(writes, expected);
        finishWrite?.();
        manager._pendingDisplaySwitch = false;
        finishMove();
        await reset;
        await new Promise(resolve => setImmediate(resolve));
        if (scenario === 'cached') expected.push([500, 400, scale, 1000, 1000, false]);
        assert.deepEqual(writes, expected);
        if (scenario === 'newer save') {
            assert.deepEqual([manager.currentModel.x, manager.currentModel.y, manager.currentModel.scale.x], [1556, 120, 1]);
        }
    });
}

for (const [mode, width, height] of [['smaller window', 900, 600], ['larger window', 1000, 800],
    ['cropped', 1600, 900], ['return ball', 1000, 800]]) {
    test(`exit during a screen move resets position, scale and viewport together: ${mode}`, async () => {
        const events = new EventTarget();
        const writes = [];
        const { manager, coreWindow } = createPositionSaveHarness(async (_, request) => {
            writes.push(JSON.parse(request.body));
            return { json: async () => ({ success: true }) };
        }, undefined, undefined, null);
        coreWindow.addEventListener = events.addEventListener.bind(events);
        coreWindow.removeEventListener = events.removeEventListener.bind(events);
        coreWindow.__NEKO_IS_ELECTRON_PET__ = true;
        [coreWindow.innerWidth, coreWindow.innerHeight] = mode === 'smaller window' ? [900, 600]
            : mode === 'larger window' ? [1500, 1200] : [100, 100];
        if (mode === 'cropped') {
            coreWindow.__nekoNiriPetPhysicalCrop = { getLayoutState: () => ({ enabled: true, virtualBounds: { width, height } }) };
        }
        Object.assign(manager.currentModel, { width: 200, height: 300 });
        let finish;
        manager._pendingDisplaySwitch = true;
        manager._live2DDisplaySwitchIdlePromise = new Promise(resolve => { finish = resolve; });
        const reset = manager.resetModelPosition();
        events.dispatchEvent(new Event('pagehide'));
        finish();
        await reset;
        assert.equal(writes.length, 1);
        assert.deepEqual(writes[0].viewport, { width, height });
        assert.deepEqual(writes[0].position, { x: width - 70, y: height - 75 });
        assert.equal(writes[0].scale.x, Math.min(width * 0.6, height * 0.75) / 7000);
    });
}

for (const scenario of ['exit', 'failed lookup', 'reset']) {
    test(`a cross-display layout keeps its confirmed display origin during a pending lookup: ${scenario}`, async () => {
        const first = { id: 'a', bounds: { x: 0, y: 0, width: 1000, height: 800 } };
        const second = { id: 'b', bounds: { x: -1000, y: -100, width: 1000, height: 800 } };
        const currentDisplay = { ...first };
        const interaction = createHarness({ currentDisplay });
        const events = new EventTarget();
        const writes = [];
        const { manager, coreWindow } = createPositionSaveHarness(async (_, request) => {
            writes.push({ body: JSON.parse(request.body), keepalive: request.keepalive });
            return { json: async () => ({ success: true }) };
        });
        coreWindow.addEventListener = events.addEventListener.bind(events);
        coreWindow.removeEventListener = events.removeEventListener.bind(events);
        for (const name of ['_savePositionAfterInteraction', '_getSettledLive2DDisplay',
            'getModelDrawableScreenRects', '_checkAndSwitchDisplay']) {
            manager[name] = interaction.Live2DManager.prototype[name];
        }
        const screen = interaction.window.electronScreen;
        screen.getAllDisplays = async () => [first, second];
        screen.moveWindowToDisplay = async () => {
            // Window content starts below the menu bar. Restore by display bounds, not the window origin.
            Object.assign(currentDisplay, second, { screenX: -1000, screenY: -76 });
            return { success: true, bounds: second.bounds, windowBounds: { ...second.bounds, y: -76 } };
        };
        manager.currentModel.x = -350;
        const switching = manager._checkAndSwitchDisplay(manager.currentModel, { releaseScreenPoint: { x: -300, y: 100 } });
        await new Promise(resolve => setImmediate(resolve));
        flushNextFrame(interaction, 16);
        assert.equal(await switching, true);
        let finish;
        screen.getCurrentDisplay = () => new Promise(resolve => { finish = resolve; });
        const saving = manager._savePositionAfterInteraction();
        if (scenario === 'reset') await manager.resetModelPosition();
        if (scenario === 'exit') {
            Object.assign(currentDisplay, first, { screenX: 0, screenY: 0 });
            await interaction.refreshLive2DPeekDisplayContext(true);
            events.dispatchEvent(new Event('pagehide'));
        }
        finish(null);
        await saving;
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(writes.length, 1);
        assert.equal(writes[0].keepalive, scenario === 'exit');
        assert.equal(writes[0].body.position.x, scenario === 'reset' ? 500 : 650);
        assert.deepEqual(writes[0].body.viewport, { width: 1000, height: 800 });
        assert.deepEqual(writes[0].body.display, { screenX: -1000, screenY: -100 });
    });
}

for (const scenario of ['success', 'failure', 'other model', 'older editor']) {
    test(`a queued position respects confirmed layout writes across windows: ${scenario}`, async () => {
        const h = createLayoutWindows({ editorSuccess: scenario !== 'failure', delayEditor: scenario === 'older editor' });
        await h.manager._savePositionAfterInteraction();
        const earlier = scenario === 'older editor' ? h.saveEditor() : null;
        h.manager.currentModel.x = 900;
        await h.manager._savePositionAfterInteraction();
        if (earlier) h.finishEditor();
        assert.equal(await (earlier || h.saveEditor(scenario === 'other model' ? 'other.model3.json' : undefined)),
            scenario !== 'failure');
        h.finishHome();
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(h.writes, scenario === 'success' ? [1556, 800] : [1556, 800, 900]);
        h.manager.currentModel.x = 700;
        await h.manager._savePositionAfterInteraction();
        assert.equal(h.writes.at(-1), 700);
    });
}

for (const editorSuccess of [true, false]) {
    test(`queued reset respects a newer layout only after confirmation (success: ${editorSuccess})`, async () => {
        const h = createLayoutWindows({ editorSuccess });
        await h.manager._savePositionAfterInteraction();
        const reset = h.manager.resetModelPosition();
        assert.equal(h.manager.currentModel.x, 500);
        assert.equal(await h.saveEditor(), editorSuccess);
        h.finishHome();
        await reset;
        assert.deepEqual(h.writes, editorSuccess ? [1556, 800] : [1556, 800, 500]);
    });
}

for (const status of [200, 500]) {
    test(`manual save headers protect the persisted layout before a delayed body (HTTP ${status})`, async () => {
        const h = createLayoutWindows();
        await h.manager._savePositionAfterInteraction();
        h.manager.currentModel.x = 900;
        await h.manager._savePositionAfterInteraction();
        let finishBody;
        const manual = createPositionSaveHarness(async () => ({
            status, headers: new Headers({ 'Content-Type': 'application/json' }),
            json: () => new Promise(resolve => { finishBody = () => resolve({ success: status === 200 }); })
        }));
        manual.coreWindow.localStorage = h.coreWindow.localStorage;
        const saving = manual.manager.saveUserPreferences(h.manager._lastLoadedModelPath,
            { x: 700, y: 480 }, h.manager.currentModel.scale);
        await new Promise(resolve => setImmediate(resolve));
        h.finishHome();
        await new Promise(resolve => setImmediate(resolve));
        finishBody();
        assert.equal(await saving, status === 200);
        assert.deepEqual(h.writes, status === 200 ? [1556] : [1556, 900]);
    });
}

test('a newer editor layout supersedes a position still awaiting its display lookup', async () => {
    const h = createLayoutWindows();
    let finishLookup;
    h.window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => { finishLookup = resolve; }) };
    const pending = h.manager._savePositionAfterInteraction();
    assert.equal(await h.saveEditor(), true);
    finishLookup(null);
    await pending;
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(h.writes, [800]);
});

test('without Web Locks a confirmed layout wins a same-millisecond tie between independent renderers', async () => {
    const h = createLayoutWindows({ clock: class extends Date { static now() { return 1700000000000; } } });
    // The editor reads the counter before the home window's increment becomes visible.
    const shared = h.coreWindow.localStorage;
    h.editor.coreWindow.localStorage = {
        ...shared,
        getItem: key => key === 'neko.live2d.layoutSequence' ? null : shared.getItem(key)
    };
    let finishLookup;
    h.window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => { finishLookup = resolve; }) };
    const pending = h.manager._savePositionAfterInteraction();
    const homeSequence = shared.getItem('neko.live2d.layoutSequence');
    assert.equal(await h.saveEditor(), true);
    assert.equal(shared.getItem('neko.live2d.savedLayout:peek.model3.json'), homeSequence);
    finishLookup(null);
    await pending;
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(h.writes, [800]);
});

for (const editorFirst of [true, false]) {
    test(`same-tick layout reservations keep the later capture (editor first: ${editorFirst})`, async () => {
        const h = createLayoutWindows({
            delayEditor: editorFirst,
            clock: class extends Date { static now() { return 1700000000000; } }
        });
        const shared = h.coreWindow.localStorage;
        const second = editorFirst ? h.coreWindow : h.editor.coreWindow;
        const sequenceKey = 'neko.live2d.layoutSequence';
        // Both renderers read the same counter before either synchronous increment becomes visible.
        second.localStorage = {
            ...shared,
            getItem: key => key === sequenceKey ? null : shared.getItem(key)
        };
        let tail = Promise.resolve();
        const locks = { request(_key, _options, callback) {
            tail = tail.then(callback);
            return tail;
        } };
        h.coreWindow.navigator = h.editor.coreWindow.navigator = { locks };
        let finishLookup;
        h.window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => { finishLookup = resolve; }) };
        const earlier = editorFirst ? h.saveEditor() : null;
        const drag = h.manager._savePositionAfterInteraction();
        const editor = earlier || h.saveEditor();
        assert.equal(shared.getItem(sequenceKey), '1700000000000000');
        if (editorFirst) h.finishEditor();
        assert.equal(await editor, true);
        finishLookup(null);
        await drag;
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(h.writes, editorFirst ? [800, 1556] : [800]);
    });
}

test('an older renderer cannot lower the confirmed sequence during an overlapping confirmation', async () => {
    const h = createLayoutWindows();
    const path = h.manager._lastLoadedModelPath;
    const key = 'neko.live2d.savedLayout:' + path;
    const shared = h.coreWindow.localStorage;
    let tail = Promise.resolve();
    const locks = {
        request(name, _options, callback) {
            assert.equal(name, key);
            tail = tail.then(callback);
            return tail;
        }
    };
    h.coreWindow.navigator = h.editor.coreWindow.navigator = { locks };
    const first = h.manager._beginLive2DLayoutWrite(path);
    const pending = h.manager._beginLive2DLayoutWrite(path);
    const latest = h.editor.manager._beginLive2DLayoutWrite(path);
    const newestId = shared.getItem('neko.live2d.layoutSequence');
    let overlapping;
    h.coreWindow.localStorage = {
        ...shared,
        setItem(name, value) {
            // The editor confirms after the first renderer read its previous value.
            if (name === key) overlapping = latest.confirm();
            shared.setItem(name, value);
        }
    };
    await first.confirm();
    await overlapping;
    assert.equal(shared.getItem(key), newestId);
    assert.equal(pending.superseded(), true);
});

test('denied Web Locks still allow the editor to confirm its layout through shared storage', async () => {
    const h = createLayoutWindows();
    h.editor.coreWindow.navigator = { locks: { async request() { throw new Error('denied'); } } };
    const old = h.manager._beginLive2DLayoutWrite(h.manager._lastLoadedModelPath);
    assert.equal(await h.saveEditor(), true);
    assert.equal(old.superseded(), true);
});

test('a delayed parameter mirror does not retire a newer home drag waiting for its display', async () => {
    const h = createLayoutWindows();
    const source = fs.readFileSync(path.join(projectRoot, 'static/js/live2d_parameter_editor.js'), 'utf8');
    const start = source.indexOf('async function persistParameterDraft(');
    const persist = vm.runInNewContext(`(${source.slice(start, source.indexOf('\n}', start) + 2)})`);
    let finishMirror, finishLookup;
    const saving = persist({ name: 'peek', path: h.manager._lastLoadedModelPath },
        { x: 800, y: 400, scale: { x: 1, y: 1 } }, { ParamAngleX: 1 }, {
            manager: h.editor.manager,
            fetchImpl: () => new Promise(resolve => { finishMirror = resolve; })
        });
    h.window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => { finishLookup = resolve; }) };
    const pending = h.manager._savePositionAfterInteraction();
    finishMirror({ json: async () => ({ success: true }) });
    assert.equal((await saving).prefSuccess, true);
    finishLookup(null);
    await pending;
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(h.writes, [800, 1556]);
});

test('blocked browser storage still allows the same window to supersede queued positions', async () => {
    const h = createLayoutWindows();
    Object.defineProperty(h.coreWindow, 'localStorage', { get() { throw new Error('blocked'); } });
    await h.manager._savePositionAfterInteraction();
    h.manager.currentModel.x = 900;
    await h.manager._savePositionAfterInteraction();
    const success = await h.manager.saveUserPreferences(h.manager._lastLoadedModelPath,
        { x: 800, y: 400 }, { x: 1, y: 1 }, {}, null, null, 'replace');
    h.finishHome();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(success, true);
    assert.deepEqual(h.writes, [1556, 800]);
});

test('viewer mode does not reserve a layout write in shared storage', async () => {
    const h = createLayoutWindows();
    h.window.isViewerMode = h.coreWindow.isViewerMode = true;
    let updates = 0;
    h.coreWindow.localStorage.setItem = () => { updates++; };
    await h.manager._savePositionAfterInteraction();
    assert.equal(updates, 0);
    assert.deepEqual(h.writes, []);
});

test('reset retires a wheel snapshot before a cancelled drag can flush it', async () => {
    const drag = startPeekReleaseWithWheel(140);
    const manager = drag.window.live2dManager;
    await drag.reply();
    await drag.settle();
    drag.wheel(-100);
    const core = createCoreHarness();
    core.window.nekoDesktopLive2dDefaultPosition = () => ({ x: 500, y: 400 });
    drag.model.anchor = { set() {} };
    manager.pixi_app.renderer = { screen: { width: 1000, height: 800 } };
    const positions = [];
    manager.saveUserPreferences = async (_, position) => {
        positions.push(position.x);
        return true;
    };
    manager._applyLive2DPositionReset = core.Live2DManager.prototype._applyLive2DPositionReset;
    await core.Live2DManager.prototype.resetModelPosition.call(manager);
    cancelMovedDrag(drag, 1300);
    await drag.runSnap();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(positions, [500]);
});

test('reset at unchanged scale invalidates a delayed peek release before placement', async () => {
    const { window, model, send, settlements } = startPowerSavePeekDrag();
    const manager = window.live2dManager;
    const core = createCoreHarness({ innerWidth: 7000, innerHeight: 7000 });
    core.window.nekoDesktopLive2dDefaultPosition = () => ({ x: 500, y: 400 });
    manager.pixi_app = { renderer: { screen: core.window.screen } };
    model.anchor = { set() {} };
    model.scale.set = value => { model.scale.x = model.scale.y = value; };
    model.scale.set(0.5);
    let finish;
    window.electronScreen = { getCursorPoint: () => new Promise(resolve => { finish = resolve; }) };
    send('pointerup', 130, 350);
    manager._applyLive2DPositionReset = core.Live2DManager.prototype._applyLive2DPositionReset;
    await core.Live2DManager.prototype.resetModelPosition.call(manager);
    assert.equal(model.scale.x, 0.5);
    finish({ screenX: 1598, screenY: 464 });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([model.x, model.y], [500, 400]);
    assert.deepEqual(settlements, []);
});

test('a cancelled drag during the wheel snap save retains the animation endpoint', async () => {
    const drag = startPeekReleaseWithWheel(140);
    const manager = drag.window.live2dManager;
    manager._checkAndPerformSnap = async () => false;
    await drag.reply();
    await drag.settle();
    delete manager._checkAndPerformSnap;
    manager._checkSnapRequired = async () => ({ startX: 1587, startY: 437, targetX: 1500, targetY: 430 });
    let finishLookup;
    const lookup = new Promise(resolve => { finishLookup = resolve; });
    drag.window.electronScreen.getCurrentDisplay = () => lookup;
    const saves = [];
    manager.saveUserPreferences = async (_, position, scale) => {
        saves.push([position.x, position.y, scale.x]);
        return true;
    };
    drag.wheel(-100);
    const snapping = drag.runSnap();
    await waitForQueuedFrame(drag);
    flushNextFrame(drag);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([drag.model.x, drag.model.y], [1500, 430]);
    cancelMovedDrag(drag, 1300);
    finishLookup(null);
    await snapping;
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(saves, [[1500, 430, 1.08]]);
});

test('peek drag coalesces cursor reads and ignores an outstanding sample after cancellation', async () => {
    const { window, model, send, settlements } = startPowerSavePeekDrag();
    const pending = [];
    window.electronScreen = { getCursorPoint: () => new Promise(resolve => pending.push(resolve)) };
    send('pointermove', 134, 347);
    send('pointermove', 133, 348);
    send('pointermove', 132, 349);
    assert.equal(pending.length, 1);
    send('pointercancel', 132, 349);
    pending[0]({ screenX: 1600, screenY: 463 });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(pending.length, 1);
    assert.deepEqual([model.x, model.y], [1587, 437]);
    assert.deepEqual(settlements, []);
});

test('a curtain raised after pointerup preserves the pending peek release', async () => {
    const { window, send, settlements, bodyClasses } = startPowerSavePeekDrag();
    let finish;
    window.electronScreen = { getCursorPoint: () => new Promise(resolve => { finish = resolve; }) };
    send('pointerup', 130, 350);
    bodyClasses.add('neko-gal-curtain-on');
    finish({ screenX: 1598, screenY: 464 });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(settlements, [[1577, 443, 1598, 464]]);
});

for (const cropped of [true, false]) {
    test(`a moving theater stage cannot shift the saved peek release (cropped event: ${cropped})`, async () => {
        const bounds = { x: 1, y: 1, width: 1706, height: 1066 };
        const drag = startPowerSavePeekDrag({ currentDisplay: { id: 'a', bounds }, width: 100 });
        const { window, model, send, bodyClasses } = drag;
        const manager = window.live2dManager;
        delete manager._settleLive2DDragTerminal;
        window.innerWidth = bounds.width;
        window.innerHeight = bounds.height;
        manager._lastLoadedModelPath = 'peek.model3.json';
        const saved = [];
        manager.saveUserPreferences = async (_, position) => { saved.push([position.x, position.y]); return true; };
        const stage = model.parent = {
            x: 0, y: 0, scale: 1,
            toLocal(p) { return { x: (p.x - this.x) / this.scale, y: (p.y - this.y) / this.scale }; }
        };
        model.toGlobal = p => ({ x: stage.x + (model.x + p.x) * stage.scale, y: stage.y + (model.y + p.y) * stage.scale });
        model.getBounds = () => ({
            ...model.toGlobal({ x: 0, y: 0 }), width: 100 * stage.scale, height: 600 * stage.scale
        });
        let finish;
        window.electronScreen.getCursorPoint = () => new Promise(resolve => { finish = resolve; });
        send('pointerup', cropped ? 130 : 1350, cropped ? 350 : 463);
        bodyClasses.add('neko-gal-curtain-on');
        Object.assign(stage, { x: 1800, y: 100, scale: 0.66 });
        finish({ screenX: cropped ? 1598 : 1351, screenY: 464 });
        await new Promise(resolve => setImmediate(resolve));
        for (let n = 0; n < 5 && drag.rafQueue.length; n++) {
            flushNextFrame(drag, 16 + 500 * n);
            await new Promise(resolve => setImmediate(resolve));
        }
        const expected = [cropped ? 1577 : 1330, 443];
        assert.deepEqual([model.x, model.y], expected);
        assert.deepEqual(saved, [expected]);
    });
}

for (const hideBeforeReply of [false, true]) {
    test(`curtain blocks a pending peek move even if hidden before reply: ${hideBeforeReply}`, async () => {
        const { window, model, send, settlements, bodyClasses } = startPowerSavePeekDrag();
        let finish;
        window.electronScreen = { getCursorPoint: () => new Promise(resolve => { finish = resolve; }) };
        send('pointermove', 130, 350);
        bodyClasses.add('neko-gal-curtain-on');
        if (hideBeforeReply) {
            send('pointermove', 125, 352);
            bodyClasses.delete('neko-gal-curtain-on');
        }
        finish({ screenX: 1598, screenY: 464 });
        await new Promise(resolve => setImmediate(resolve));
        bodyClasses.delete('neko-gal-curtain-on');
        window.electronScreen.getCursorPoint = async () => ({ screenX: 1598, screenY: 464 });
        send('pointerup', 130, 350);
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual([model.x, model.y], [1587, 437]);
        assert.deepEqual(settlements, []);
    });
}

for (const action of ['blur', 'pointercancel', 'click', 'cancelled click', 'drag']) {
    test(`a pending peek release followed by ${action} retains only the correct drag`, async () => {
        const { window, model, send, settlements, down } = startPowerSavePeekDrag();
        let finish;
        window.electronScreen = { getCursorPoint: () => new Promise(resolve => { finish = resolve; }) };
        const hints = [];
        window.NekoAvatarMultiScreenDragHint = {
            recordPointerEdgeRelease: (_, p) => hints.push([p.startScreenX, p.startScreenY, p.screenX, p.screenY])
        };
        send('pointerup', 130, 350);
        if (action === 'click' || action === 'cancelled click' || action === 'drag') {
            down({ data: { global: { x: 1630, y: 500 }, originalEvent: { screenX: 1631, screenY: 501 } } });
            if (action === 'drag') {
                send('pointermove', 1530, 550);
            } else if (action === 'cancelled click') {
                send('pointercancel', 1630, 500);
            } else {
                window.live2dManager._canTriggerTouchSetArea = () => false;
                send('pointerup', 1630, 500);
            }
        } else {
            send(action, 130, 350);
        }
        finish({ screenX: 1598, screenY: 464 });
        await new Promise(resolve => setImmediate(resolve));
        if (action === 'click' || action === 'cancelled click') {
            assert.deepEqual(settlements, [[1577, 443, 1598, 464]]);
            assert.deepEqual(hints, [[1588, 334, 1598, 464]]);
        } else {
            assert.deepEqual([model.x, model.y], action === 'drag' ? [1487, 487] : [1587, 437]);
            assert.deepEqual(settlements, []);
            assert.deepEqual(hints, []);
        }
    });
}

test('pointerup snapshots settlement context before an asynchronous release hint', async () => {
    const canvas = { style: {} };
    const harness = createHarness({ controls: { 'live2d-canvas': canvas } });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const modelListeners = new Map();
    let releaseHint;
    let receivedOptions = null;
    model.parent = null;
    model.toLocal = (point) => ({ x: point.x - model.x, y: point.y - model.y });
    model.toGlobal = (point) => ({ x: point.x + model.x, y: point.y + model.y });
    model.on = (type, handler) => {
        modelListeners.set(type, handler);
        return model;
    };
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager.isLocked = false;
    manager._settleLive2DDragTerminal = async (_model, options) => {
        receivedOptions = options;
        return true;
    };
    harness.window.live2dManager = manager;
    harness.window.NekoAvatarMultiScreenDragHint = {
        recordPointerEdgeApproach: async () => false,
        recordPointerEdgeRelease: () => new Promise((resolve) => {
            releaseHint = resolve;
        })
    };

    manager.setupDragAndDrop(model);
    modelListeners.get('pointerdown')({
        data: {
            global: { x: 100, y: 100 },
            originalEvent: { screenX: 100, screenY: 100 }
        }
    });
    harness.window.dispatchEvent({
        type: 'pointermove',
        clientX: 150,
        clientY: 100,
        screenX: 150,
        screenY: 100
    });
    harness.window.dispatchEvent({ type: 'pointerup', screenX: 160, screenY: 100 });
    await Promise.resolve();

    modelListeners.get('pointerdown')({
        data: {
            global: { x: 200, y: 100 },
            originalEvent: { screenX: 200, screenY: 100 }
        }
    });
    harness.window.dispatchEvent({
        type: 'pointermove',
        clientX: 250,
        clientY: 100,
        screenX: 250,
        screenY: 100
    });
    releaseHint(false);
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(manager._live2DDragGeneration, 2);
    assert.deepEqual(JSON.parse(JSON.stringify(receivedOptions)), {
        startScreenPoint: { x: 100, y: 100 },
        releaseScreenPoint: { x: 160, y: 100 },
        startedFromPeek: false,
        dragGeneration: 1
    });
});

test('pointerdown without threshold movement does not invalidate an older settlement', () => {
    const canvas = { style: {} };
    const harness = createHarness({ controls: { 'live2d-canvas': canvas } });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const modelListeners = new Map();
    model.parent = null;
    model.toLocal = (point) => ({ x: point.x - model.x, y: point.y - model.y });
    model.toGlobal = (point) => ({ x: point.x + model.x, y: point.y + model.y });
    model.on = (type, handler) => {
        modelListeners.set(type, handler);
        return model;
    };
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 7;
    harness.window.live2dManager = manager;

    manager.setupDragAndDrop(model);
    modelListeners.get('pointerdown')({
        data: {
            global: { x: 100, y: 100 },
            originalEvent: { screenX: 100, screenY: 100 }
        }
    });
    harness.window.dispatchEvent({
        type: 'pointermove',
        clientX: 101,
        clientY: 100,
        screenX: 101,
        screenY: 100
    });

    assert.equal(manager._live2DDragGeneration, 7);
});

test('threshold movement synchronously releases a stale snap before terminal settlement', () => {
    const canvas = { style: {} };
    const harness = createHarness({ controls: { 'live2d-canvas': canvas } });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const modelListeners = new Map();
    model.parent = null;
    model.toLocal = (point) => ({ x: point.x - model.x, y: point.y - model.y });
    model.toGlobal = (point) => ({ x: point.x + model.x, y: point.y + model.y });
    model.on = (type, handler) => {
        modelListeners.set(type, handler);
        return model;
    };
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 3;
    manager._isSnapping = true;
    manager._live2DActiveSnapAnimation = {};
    harness.window.live2dManager = manager;

    manager.setupDragAndDrop(model);
    modelListeners.get('pointerdown')({
        data: {
            global: { x: 100, y: 100 },
            originalEvent: { screenX: 100, screenY: 100 }
        }
    });
    harness.window.dispatchEvent({
        type: 'pointermove',
        clientX: 150,
        clientY: 100,
        screenX: 150,
        screenY: 100
    });

    assert.equal(manager._live2DDragGeneration, 4);
    assert.equal(manager._isSnapping, false);
    assert.equal(manager._live2DActiveSnapAnimation, null);
});

test('stale terminal snap animation stops before writing the next drag position', async () => {
    const harness = createHarness({ widgetModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: -400, y: 120, width: 500, height: 600 });
    let saveCalls = 0;
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 1;
    manager._checkAndSwitchDisplay = async () => false;
    manager._checkSnapRequired = async () => ({
        startX: -400,
        startY: 120,
        targetX: 5,
        targetY: 120,
        overflow: { left: 400, right: 0, top: 0, bottom: 0 }
    });
    manager._savePositionAfterInteraction = async () => {
        saveCalls += 1;
    };

    const settlement = manager._settleLive2DDragTerminal(model, { dragGeneration: 1 });
    await waitForQueuedFrame(harness);
    manager._live2DDragGeneration = 2;
    model.x = 240;
    flushNextFrame(harness, 16);

    assert.equal(await settlement, false);
    assert.equal(model.x, 240);
    assert.equal(saveCalls, 0);
    assert.equal(manager._isSnapping, false);
    assert.equal(manager._live2DActiveSnapAnimation, null);
});

test('cancelled unguarded snap animation stops before overwriting drag coordinates', async () => {
    const harness = createHarness({ widgetModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: -400, y: 120, width: 500, height: 600 });

    const animation = manager._performSnapAnimation(model, {
        startX: -400,
        startY: 120,
        targetX: 5,
        targetY: 120,
        overflow: { left: 400, right: 0, top: 0, bottom: 0 }
    });
    await waitForQueuedFrame(harness);

    manager._live2DActiveSnapAnimation = null;
    manager._isSnapping = false;
    model.x = 240;
    flushNextFrame(harness, 16);

    assert.equal(await animation, false);
    assert.equal(model.x, 240);
    assert.equal(manager._isSnapping, false);
    assert.equal(manager._live2DActiveSnapAnimation, null);
});

test('threshold movement cancels a Peek transition created after pointerdown', async () => {
    const canvas = { style: {} };
    const harness = createHarness({ controls: { 'live2d-canvas': canvas } });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0, y: 120, width: 500, height: 600 });
    const modelListeners = new Map();
    model.parent = null;
    model.toLocal = (point) => ({ x: point.x - model.x, y: point.y - model.y });
    model.toGlobal = (point) => ({ x: point.x + model.x, y: point.y + model.y });
    model.on = (type, handler) => {
        modelListeners.set(type, handler);
        return model;
    };
    manager.currentModel = model;
    manager._isModelReadyForInteraction = true;
    manager._live2DDragGeneration = 1;
    manager.getModelDrawableScreenRects = () => [{
        left: 0,
        top: 120,
        right: 500,
        bottom: 720,
        width: 500,
        height: 600
    }];
    harness.window.live2dManager = manager;

    manager.setupDragAndDrop(model);
    modelListeners.get('pointerdown')({
        data: {
            global: { x: 100, y: 200 },
            originalEvent: { screenX: 100, screenY: 200 }
        }
    });
    const applyingPeek = manager._tryApplyLive2DPeek(model, null, {
        isCurrentSettlement: () => manager._live2DDragGeneration === 1
    });
    await waitForQueuedFrame(harness);
    assert.equal(manager.isLive2DPeekActive(), true);

    harness.window.dispatchEvent({
        type: 'pointermove',
        clientX: 150,
        clientY: 200,
        screenX: 150,
        screenY: 200
    });
    const draggedPosition = { x: model.x, y: model.y };
    flushNextFrame(harness, 16);

    assert.equal(await applyingPeek, false);
    assert.equal(manager._live2DDragGeneration, 2);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.deepEqual({ x: model.x, y: model.y }, draggedPosition);
    assert.equal(model.rotation, 0);
});

test('stale terminal save stops before starting persistence', async () => {
    const harness = createHarness({
        currentDisplay: {
            id: 'display-a',
            screenX: 0,
            screenY: 0,
            bounds: { x: 0, y: 0, width: 1000, height: 800 },
            workArea: { x: 0, y: 0, width: 1000, height: 800 }
        }
    });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 100, y: 120, width: 500, height: 600 });
    let resolveDisplay;
    let current = true;
    let saveCalls = 0;
    manager.currentModel = model;
    manager._lastLoadedModelPath = 'model.json';
    manager.pixi_app = {
        renderer: { screen: { width: 1000, height: 800 } }
    };
    harness.window.electronScreen.getCurrentDisplay = () => new Promise((resolve) => {
        resolveDisplay = resolve;
    });
    manager.saveUserPreferences = () => {
        saveCalls += 1;
        return Promise.resolve(true);
    };

    const saving = manager._savePositionAfterInteraction({
        isCurrentSettlement: () => current
    });
    current = false;
    resolveDisplay({ screenX: 0, screenY: 0 });

    assert.equal(await saving, false);
    assert.equal(saveCalls, 0);
});

test('peek application rechecks settlement generation after display refresh', async () => {
    const currentDisplay = {
        id: 'display-a',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    let releaseSnapshot;
    let current = true;
    harness.window.electronScreen.getDesktopCoordinateSnapshot = () => new Promise((resolve) => {
        releaseSnapshot = resolve;
    });

    const applying = manager._tryApplyLive2DPeek(model, null, {
        isCurrentSettlement: () => current
    });
    await Promise.resolve();
    await Promise.resolve();
    current = false;
    releaseSnapshot({
        version: 2,
        revision: 1,
        display: {
            id: 'display-a',
            bounds: currentDisplay.bounds,
            workArea: currentDisplay.workArea
        },
        window: { settled: true },
        renderer: { screenOrigin: { x: 0, y: 0 } }
    });

    assert.equal(await applying, false);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(harness.rafQueue.length, 0);
});

test('release pointer selects display instead of an oversize model center', async () => {
    const currentDisplay = {
        id: 'display-a',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 1980, y: 120, width: 1200, height: 600 });
    const displays = [
        { id: 'display-a', screenX: 0, screenY: 0, width: 1000, height: 800 },
        { id: 'display-b', screenX: 1000, screenY: 0, width: 2000, height: 1600 }
    ];
    let moveCalls = 0;
    harness.window.electronScreen.getAllDisplays = async () => displays;
    harness.window.electronScreen.moveWindowToDisplay = async () => {
        moveCalls += 1;
        return { success: true };
    };

    assert.equal(await manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 900, y: 120 }
    }), false);
    assert.equal(moveCalls, 0, 'model center on display B must not override pointer released on display A');
});

test('release pointer on another display still performs the ordinary display switch', async () => {
    const currentDisplay = {
        id: 'display-a',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 700, y: 120, width: 500, height: 600 });
    const displays = [
        { id: 'display-a', screenX: 0, screenY: 0, width: 1000, height: 800 },
        { id: 'display-b', screenX: 1000, screenY: 0, width: 1000, height: 800 }
    ];
    const movePoints = [];
    harness.window.electronScreen.getAllDisplays = async () => displays;
    harness.window.electronScreen.moveWindowToDisplay = async (x, y) => {
        movePoints.push({ x, y });
        currentDisplay.id = 'display-b';
        currentDisplay.screenX = 1000;
        currentDisplay.bounds = { x: 1000, y: 0, width: 1000, height: 800 };
        currentDisplay.workArea = { x: 1000, y: 0, width: 1000, height: 800 };
        return {
            success: true,
            sameDisplay: false,
            windowBounds: { x: 1000, y: 0, width: 1000, height: 800 }
        };
    };

    const switching = manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 1100, y: 120 }
    });
    await new Promise((resolve) => setImmediate(resolve));
    await waitForQueuedFrame(harness);
    flushNextFrame(harness, 16);

    assert.equal(await switching, true);
    assert.deepEqual(movePoints, [{ x: 1100, y: 120 }]);
    assert.equal(model.x, -300, 'drawable center keeps its original absolute screen position');
});

test('release pointer selects Electron displays that expose geometry under bounds', async () => {
    const currentDisplay = {
        id: 'display-a',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 700, y: 120, width: 500, height: 600 });
    const movePoints = [];
    harness.window.electronScreen.getAllDisplays = async () => [
        { id: 'display-a', bounds: { x: 0, y: 0, width: 1000, height: 800 } },
        { id: 'display-b', bounds: { x: 1000, y: 0, width: 1000, height: 800 } }
    ];
    harness.window.electronScreen.moveWindowToDisplay = async (x, y) => {
        movePoints.push({ x, y });
        return { success: false };
    };

    assert.equal(await manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 1100, y: 120 }
    }), false);
    assert.deepEqual(movePoints, [{ x: 1100, y: 120 }]);
});

test('a completed stale display move rebases the newer drag without overwriting its movement', async () => {
    const currentDisplay = {
        id: 'display-a',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 700, y: 120, width: 500, height: 600 });
    const displays = [
        { id: 'display-a', screenX: 0, screenY: 0, width: 1000, height: 800 },
        { id: 'display-b', screenX: 1000, screenY: 0, width: 1000, height: 800 }
    ];
    let resolveMove;
    let current = true;
    harness.window.electronScreen.getAllDisplays = async () => displays;
    harness.window.electronScreen.moveWindowToDisplay = () => new Promise((resolve) => {
        resolveMove = resolve;
    });

    const switching = manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 1100, y: 120 },
        isCurrentSettlement: () => current
    });
    for (let attempt = 0; attempt < 10 && !resolveMove; attempt += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }

    current = false;
    model.x = 760;
    model.y = 150;
    resolveMove({
        success: true,
        sameDisplay: false,
        windowBounds: { x: 1000, y: 0, width: 1000, height: 800 }
    });

    assert.equal(await switching, false);
    assert.equal(model.x, -240, 'newer drag x delta survives the window-origin rebase');
    assert.equal(model.y, 150, 'unchanged display y origin must not alter newer drag y');
    assert.equal(manager._pendingDisplaySwitch, false);
});

test('a newer display switch waits until the older pending move finishes', async () => {
    const currentDisplay = {
        id: 'display-a',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 700, y: 120, width: 500, height: 600 });
    const displays = [
        { id: 'display-a', screenX: 0, screenY: 0, width: 1000, height: 800 },
        { id: 'display-b', screenX: 1000, screenY: 0, width: 1000, height: 800 }
    ];
    const moveResolvers = [];
    harness.window.electronScreen.getAllDisplays = async () => displays;
    harness.window.electronScreen.moveWindowToDisplay = () => new Promise((resolve) => {
        moveResolvers.push(resolve);
    });

    const firstSwitch = manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 1100, y: 120 }
    });
    const secondSwitch = manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 1100, y: 120 }
    });
    for (let attempt = 0; attempt < 10 && moveResolvers.length < 1; attempt += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(moveResolvers.length, 1, 'the newer display transaction must remain queued');
    assert.equal(manager._pendingDisplaySwitch, true);

    moveResolvers[0]({ success: false });
    assert.equal(await firstSwitch, false);
    for (let attempt = 0; attempt < 10 && moveResolvers.length < 2; attempt += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(moveResolvers.length, 2);
    assert.equal(manager._pendingDisplaySwitch, true);

    moveResolvers[1]({ success: false });
    assert.equal(await secondSwitch, false);
    assert.equal(manager._pendingDisplaySwitch, false);
    assert.equal(manager._live2DPendingDisplaySwitchToken, null);
});

test('the newest display request runs last after an older move succeeds', async () => {
    const currentDisplay = {
        id: 'display-a',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 700, y: 120, width: 500, height: 600 });
    const moveRequests = [];
    const settlementsCurrent = [true, true];
    harness.window.electronScreen.getAllDisplays = async () => [
        { id: 'display-a', screenX: 0, screenY: 0, width: 1000, height: 800 },
        { id: 'display-b', screenX: 1000, screenY: 0, width: 1000, height: 800 },
        { id: 'display-c', screenX: 2000, screenY: 0, width: 1000, height: 800 }
    ];
    harness.window.electronScreen.moveWindowToDisplay = (x, y) => new Promise((resolve) => {
        moveRequests.push({ x, y, resolve });
    });

    const firstSwitch = manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 1100, y: 120 },
        isCurrentSettlement: () => settlementsCurrent[0]
    });
    const secondSwitch = manager._checkAndSwitchDisplay(model, {
        releaseScreenPoint: { x: 2100, y: 120 },
        isCurrentSettlement: () => settlementsCurrent[1]
    });
    for (let attempt = 0; attempt < 10 && moveRequests.length < 1; attempt += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.deepEqual(
        moveRequests.map(({ x, y }) => ({ x, y })),
        [{ x: 1100, y: 120 }],
        'the newer request must not race the older IPC'
    );
    assert.equal(manager._pendingDisplaySwitch, true);
    assert.equal(manager._live2DDisplaySwitchInFlightCount, 1);

    settlementsCurrent[0] = false;
    currentDisplay.id = 'display-b';
    currentDisplay.screenX = 1000;
    currentDisplay.bounds = { x: 1000, y: 0, width: 1000, height: 800 };
    currentDisplay.workArea = { x: 1000, y: 0, width: 1000, height: 800 };
    moveRequests[0].resolve({
        success: true,
        sameDisplay: false,
        windowBounds: { x: 1000, y: 0, width: 1000, height: 800 }
    });
    assert.equal(await firstSwitch, false);
    for (let attempt = 0; attempt < 10 && moveRequests.length < 2; attempt += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.deepEqual(
        moveRequests.map(({ x, y }) => ({ x, y })),
        [{ x: 1100, y: 120 }, { x: 2100, y: 120 }]
    );
    assert.equal(model.x, -300);
    assert.equal(manager._pendingDisplaySwitch, true);
    assert.equal(manager._live2DDisplaySwitchInFlightCount, 1);

    currentDisplay.id = 'display-c';
    currentDisplay.screenX = 2000;
    currentDisplay.bounds = { x: 2000, y: 0, width: 1000, height: 800 };
    currentDisplay.workArea = { x: 2000, y: 0, width: 1000, height: 800 };
    moveRequests[1].resolve({
        success: true,
        sameDisplay: false,
        windowBounds: { x: 2000, y: 0, width: 1000, height: 800 }
    });
    await new Promise((resolve) => setImmediate(resolve));
    await waitForQueuedFrame(harness);
    flushNextFrame(harness, 16);

    assert.equal(await secondSwitch, true);
    assert.equal(manager._live2DModelCoordinateScreenOrigin.x, 2000);
    assert.equal(manager._pendingDisplaySwitch, false);
    assert.equal(manager._live2DDisplaySwitchInFlightCount, 0);
});

test('edge contact follows drawable geometry instead of transparent model bounds', () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 140, width: 500 });

    manager.getModelDrawableScreenRects = () => [{
        left: 0,
        top: 150,
        right: 180,
        bottom: 650,
        width: 180,
        height: 500
    }];
    assert.equal(harness.getLive2DPeekEdgeContact(manager, model).edge, 'left');

    model.x = 0;
    manager.getModelDrawableScreenRects = () => [{
        left: 120,
        top: 150,
        right: 300,
        bottom: 650,
        width: 180,
        height: 500
    }];
    assert.equal(harness.getLive2DPeekEdgeContact(manager, model), null);
});

test('oversize edge contact requires an exact edge or explicit drag intent', async () => {
    const harness = createHarness({
        currentDisplay: {
            id: 'display-test',
            screenX: 0,
            screenY: 0,
            bounds: { x: 0, y: 0, width: 1000, height: 800 },
            workArea: { x: 0, y: 0, width: 1000, height: 800 }
        }
    });
    await harness.refreshLive2DPeekDisplayContext(true);
    const manager = new harness.Live2DManager();

    const exactLeft = createModel({ x: 0, y: 100, width: 1200, height: 600 });
    assert.equal(harness.getLive2DPeekEdgeContact(manager, exactLeft).edge, 'left');

    for (const x of [-101, -100, -99]) {
        const centered = createModel({ x, y: 100, width: 1200, height: 600 });
        assert.equal(
            harness.getLive2DPeekEdgeContact(manager, centered),
            null,
            `oversize model at x=${x} must not infer a side from overflow`
        );
    }

    const ambiguous = createModel({ x: -100, y: 100, width: 1200, height: 600 });
    const leftIntent = harness.getLive2DPeekEdgeContact(manager, ambiguous, null, {
        startScreenPoint: { x: 300, y: 300 },
        releaseScreenPoint: { x: 20, y: 300 }
    });
    const rightIntent = harness.getLive2DPeekEdgeContact(manager, ambiguous, null, {
        startScreenPoint: { x: 700, y: 300 },
        releaseScreenPoint: { x: 980, y: 300 }
    });
    assert.equal(leftIntent.edge, 'left');
    assert.equal(rightIntent.edge, 'right');
});

test('screen-coordinate drag intent fails closed without display context', () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const ambiguous = createModel({ x: -100, y: 100, width: 1200, height: 600 });

    assert.equal(harness.getLive2DPeekEdgeContact(manager, ambiguous, null, {
        startScreenPoint: { x: 300, y: 300 },
        releaseScreenPoint: { x: 20, y: 300 }
    }), null);
});

test('oversize vertical ambiguity degrades to a side edge without implicit y alignment', async () => {
    const harness = createHarness({
        currentDisplay: {
            id: 'display-test',
            screenX: 0,
            screenY: 0,
            bounds: { x: 0, y: 0, width: 1000, height: 800 },
            workArea: { x: 0, y: 0, width: 1000, height: 800 }
        }
    });
    await harness.refreshLive2DPeekDisplayContext(true);
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0, y: -100, width: 500, height: 1000 });

    const contact = harness.getLive2DPeekEdgeContact(manager, model);
    assert.equal(contact.edge, 'left');
    assert.equal(contact.verticalEdge, '');
    assert.equal(harness.settleLive2DBaseAtEdgeContact(model, contact), true);
    assert.equal(model.y, -100);

    const intendedTop = harness.getLive2DPeekEdgeContact(manager, model, null, {
        startScreenPoint: { x: 20, y: 200 },
        releaseScreenPoint: { x: 20, y: 20 }
    });
    const intendedBottom = harness.getLive2DPeekEdgeContact(manager, model, null, {
        startScreenPoint: { x: 20, y: 600 },
        releaseScreenPoint: { x: 20, y: 780 }
    });
    assert.equal(intendedTop.edge, 'top-left');
    assert.equal(intendedBottom.edge, 'bottom-left');
});

test('locked edge validation cannot reclassify an oversize model to the opposite corner', () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0, y: -200, width: 500, height: 1000 });
    const initialContact = {
        edge: 'top-left',
        side: 'left',
        verticalEdge: 'top',
        geometry: model.getBounds(),
        workArea: { left: 0, top: 0, right: 1000, bottom: 800, width: 1000, height: 800 }
    };

    assert.equal(harness.getLive2DPeekEdgeContact(manager, model).edge, 'bottom-left');
    assert.equal(
        harness.validateLive2DPeekEdgeContact(manager, model, initialContact).edge,
        'top-left'
    );
});

function attachRotatingHeadAnchors(manager, model) {
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = model.transformPoint(150, 110);
        return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
}

test('feet past the bottom edge keep a side peek while the head is above the corner zone', async () => {
    const cases = [
        { side: 'left', x: 0, scaleX: 1 },
        { side: 'right', x: 1000, scaleX: -1 }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        // 头在 y=510（工作区 64%），脚在 y=1000，已经越过 800 的底边。
        const model = createRotatingModel({ x: item.x, y: 400, scaleX: item.scaleX });
        attachRotatingHeadAnchors(manager, model);

        const contact = harness.getLive2DPeekEdgeContact(manager, model);
        assert.equal(contact.edge, item.side, `${item.side} lower drop should stay a side peek`);
        assert.equal(contact.verticalEdge, '');
        assert.equal(contact.allowBottomOverflow, true);

        assert.equal(harness.settleLive2DBaseAtEdgeContact(model, contact), true);
        assert.equal(model.y, 400, `${item.side} settle must not push the model back above the bottom edge`);
        const settled = harness.validateLive2DPeekEdgeContact(manager, model, contact);
        assert.equal(settled.edge, item.side);

        const enterPromise = manager._tryApplyLive2DPeek(model, settled);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);
        assert.equal(manager._live2DPeekState.edge, item.side);
        assertClose(manager._live2DPeekState.headAnchorRatio, 510 / 800, `${item.side} head ratio`);
        assertClose(manager.getHeadScreenAnchor().y, 510, `${item.side} head stays at the drop height`, 0.001);
    }
});

test('feet past the bottom edge become a bottom corner once the head enters the corner zone', () => {
    const cases = [
        { edge: 'bottom-left', x: 0, scaleX: 1 },
        { edge: 'bottom-right', x: 1000, scaleX: -1 }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        // 头在 y=650（工作区 81%），刚进入底部 20% 的角落区。
        const model = createRotatingModel({ x: item.x, y: 540, scaleX: item.scaleX });
        attachRotatingHeadAnchors(manager, model);

        const contact = harness.getLive2DPeekEdgeContact(manager, model);
        assert.equal(contact.edge, item.edge);
        assert.equal(contact.allowBottomOverflow, false);
    }
});

function attachScaledAnchors(manager, model, { height, headY, waistY, reliable }) {
    const head = () => model.transformPoint(150, headY);
    manager.getHeadScreenAnchor = head;
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = head();
        return { reliableHeadRect: reliable, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, waistY);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
    return head;
}

test('without a reliable head, a lower drop whose waist is past the bottom falls back to a bottom corner', async () => {
    // 工作区 1000x800。松手时头 y=630，腰分别在 y=1070 / 970，都已越过底边。
    // 侧边落位会按腰部兜底保住腰的高度，头会被带到 y=850 / 800；退回下角后头留在角上。
    const sizes = [
        { height: 1200, headY: 288, waistY: 728, y: 342 },
        { height: 900, headY: 216, waistY: 556, y: 414 }
    ];
    const sides = [
        { side: 'left', x: 0, scaleX: 1 },
        { side: 'right', x: 1000, scaleX: -1 }
    ];

    for (const size of sides.flatMap((side) => sizes.map((item) => ({ ...item, ...side })))) {
        const label = `${size.side} ${size.height}px`;
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: size.x, y: size.y, scaleX: size.scaleX, height: size.height });
        const head = attachScaledAnchors(manager, model, { ...size, reliable: false });

        const contact = harness.getLive2DPeekEdgeContact(manager, model);
        assert.equal(contact.edge, `bottom-${size.side}`, `${label} falls back to the bottom corner`);
        assert.equal(contact.allowBottomOverflow, false);

        assert.equal(harness.settleLive2DBaseAtEdgeContact(model, contact), true);
        const settled = harness.validateLive2DPeekEdgeContact(manager, model, contact);
        const enterPromise = manager._tryApplyLive2DPeek(model, settled);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);
        const finalHead = head();
        assert.ok(finalHead.y > 0 && finalHead.y < 800, `${label} head stays inside the work area, y=${finalHead.y}`);
        assert.ok(finalHead.x > 0 && finalHead.x < 1000, `${label} head stays inside the work area, x=${finalHead.x}`);
    }
});

test('without a reliable head, a lower drop whose waist is still on screen keeps the side peek', () => {
    // 头 y=510、腰 y=730、脚越过底边：腰部兜底落位后头仍在屏幕内，保留侧边。
    for (const item of [{ side: 'left', x: 0, scaleX: 1 }, { side: 'right', x: 1000, scaleX: -1 }]) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: item.x, y: 366, scaleX: item.scaleX, height: 600 });
        attachScaledAnchors(manager, model, { headY: 144, waistY: 364, reliable: false });

        const contact = harness.getLive2DPeekEdgeContact(manager, model);
        assert.equal(contact.edge, item.side);
        assert.equal(contact.allowBottomOverflow, true);
    }
});

test('without a reliable head or any waist rect, a lower side drop still clamps the head into the work area', async () => {
    // getBodyScreenRectInfo 找不到任何身体来源时返回 null，不能被当成 (0, 0) 的腰部去兜底。
    for (const item of [{ side: 'left', x: 0, scaleX: 1 }, { side: 'right', x: 1000, scaleX: -1 }]) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: item.x, y: 342, scaleX: item.scaleX, height: 1200 });
        const head = attachScaledAnchors(manager, model, { headY: 288, waistY: 728, reliable: false });
        manager.getBodyScreenRectInfo = () => null;

        const contact = harness.getLive2DPeekEdgeContact(manager, model);
        assert.equal(contact.edge, item.side);

        assert.equal(harness.settleLive2DBaseAtEdgeContact(model, contact), true);
        const settled = harness.validateLive2DPeekEdgeContact(manager, model, contact);
        const enterPromise = manager._tryApplyLive2DPeek(model, settled);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);
        const finalHead = head();
        assert.ok(finalHead.y > 0 && finalHead.y < 800, `${item.side} head stays inside the work area, y=${finalHead.y}`);
    }
});

test('a reliable head keeps the side peek even when the waist is past the bottom', async () => {
    for (const item of [{ side: 'left', x: 0, scaleX: 1 }, { side: 'right', x: 1000, scaleX: -1 }]) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: item.x, y: 342, scaleX: item.scaleX, height: 1200 });
        const head = attachScaledAnchors(manager, model, { headY: 288, waistY: 728, reliable: true });

        const contact = harness.getLive2DPeekEdgeContact(manager, model);
        assert.equal(contact.edge, item.side, `${item.side} reliable head stays a side peek`);
        assert.equal(contact.allowBottomOverflow, true);

        assert.equal(harness.settleLive2DBaseAtEdgeContact(model, contact), true);
        const settled = harness.validateLive2DPeekEdgeContact(manager, model, contact);
        const enterPromise = manager._tryApplyLive2DPeek(model, settled);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);
        assertClose(head().y, 630, `${item.side} head stays at the drop height`, 0.001);
    }
});

test('bottom corner zone scales with the model so small models need the same drop depth', () => {
    // 工作区高 800。下角区取「工作区底部 20%（160px）」和「身高 26%」中较小的一个，
    // 头在身高 24% 处时约等于一半身子越过底边，和模型大小无关。
    for (const height of [150, 200, 300, 400]) {
        const headLocalY = height * 0.24;
        const classify = (feetY) => {
            const harness = createHarness();
            const manager = new harness.Live2DManager();
            const model = createRotatingModel({ x: 0, y: feetY - height, height });
            const head = () => model.transformPoint(150, headLocalY);
            manager.getHeadScreenAnchor = head;
            manager.getHeadDetectionGeometryInfo = () => {
                const anchor = head();
                return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
            };
            return harness.getLive2DPeekEdgeContact(manager, model);
        };

        const feetOnBottom = classify(800);
        assert.equal(feetOnBottom.edge, 'left', `${height}px model with feet on the bottom edge stays a side peek`);
        assert.equal(feetOnBottom.allowBottomOverflow, true);

        assert.equal(classify(800 + height * 0.45).edge, 'left', `${height}px model 45% past the bottom stays a side peek`);
        const halfPast = classify(800 + height * 0.52);
        assert.equal(halfPast.edge, 'bottom-left', `${height}px model about half past the bottom becomes a corner`);
        assert.equal(halfPast.allowBottomOverflow, false);
    }
});

test('restoring any dynamic side-peek transform keeps the grabbed model-local point under the pointer', () => {
    const harness = createHarness();
    for (const degrees of [55, 41.5, 28, -55, -41.5, -28]) {
        const model = createRotatingModel({ x: -180, y: 100, width: 300, height: 600 });
        model.rotation = degrees * Math.PI / 180;
        model.scale.x = degrees > 0 ? 1 : -1;
        const pointer = model.toGlobal({ x: 70, y: 90 });
        const localGrab = harness.getLive2DModelLocalGrabPoint(model, pointer);

        model.x = 40;
        model.y = 120;
        model.rotation = 0;
        model.scale.x = 1;
        assert.equal(harness.placeLive2DGrabPointAtPointer(model, localGrab, pointer), true);
        const restored = model.toGlobal(localGrab);
        assert.ok(
            Math.abs(restored.x - pointer.x) < 1e-9,
            `${degrees}deg x mismatch: ${restored.x} vs ${pointer.x}`
        );
        assert.ok(
            Math.abs(restored.y - pointer.y) < 1e-9,
            `${degrees}deg y mismatch: ${restored.y} vs ${pointer.y}`
        );
    }
});

test('edge peek enter naturally moves model offscreen and reports visible bounds', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });

    const promise = manager._tryApplyLive2DPeek(model);
    assert.equal(manager.isLive2DPeekActive(), true);
    flushNextFrame(harness);
    const entered = await promise;

    assert.equal(entered, true);
    assert.equal(model.x, -390);
    assert.equal(model.y, 120);
    assert.equal(model.rotation, 60 * Math.PI / 180);
    assert.equal(model.scale.x, 1);
    assert.deepEqual(JSON.parse(JSON.stringify(manager._live2DPeekState.visibleBounds)), {
        left: 0,
        right: 110,
        top: 120,
        bottom: 720,
        width: 110,
        height: 600,
        centerX: 55,
        centerY: 420
    });
    assert.equal(harness.bodyClasses.has('neko-live2d-peek'), true);
});

test('restore anchor stores semantic display identity without absolute coordinates', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    harness.window.live2dManager = manager;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    const anchor = harness.window.nekoLive2DPeek.captureRestoreAnchor();

    assert.equal(anchor.side, 'left');
    assert.equal(anchor.facing, 'inward');
    assert.equal(anchor.display.id, 'display-test');
    assert.equal(anchor.display.scaleFactor, 1.25);
    assert.equal('screenX' in anchor.display, false);
    assert.equal('screenY' in anchor.display, false);
});

test('goodbye capture and semantic restore preserve a precise side head pose', async () => {
    const harness = createHarness({ reducedMotion: true });
    const manager = new harness.Live2DManager();
    const ratio = 0.65;
    const model = createRotatingModel({ x: 0, y: ratio * 800 - 110 });
    manager.currentModel = model;
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = model.transformPoint(150, 110);
        return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
    harness.window.live2dManager = manager;
    const workArea = { left: 0, top: 0, right: 1000, bottom: 800, width: 1000, height: 800 };

    assert.equal(await manager._tryApplyLive2DPeek(model, {
        edge: 'left',
        side: 'left',
        verticalEdge: '',
        geometry: model.getBounds(),
        workArea
    }), true);
    const originalRotation = manager._live2DPeekState.peekRotation;
    const goodbyeEvent = { type: 'live2d-goodbye-click', detail: {} };
    harness.window.dispatchEvent(goodbyeEvent);
    const anchor = goodbyeEvent.detail.edgeAnchor;

    assert.equal(anchor.kind, 'live2d-edge-peek');
    assert.equal(anchor.edge, 'left');
    assertClose(anchor.headAnchorRatio, ratio, 'captured head ratio');
    assert.equal(manager.isLive2DPeekActive(), false);

    model.x = 350;
    model.y = 100;
    assert.equal(await harness.window.nekoLive2DPeek.restoreAnchor(anchor), true);
    assertClose(manager._live2DPeekState.headAnchorRatio, ratio, 'restored head ratio');
    assertClose(manager._live2DPeekState.peekRotation, originalRotation, 'restored rotation');
    assertClose(manager.getHeadScreenAnchor().y, ratio * workArea.height, 'restored head y', 0.001);
});

test('legacy and invalid side restore anchors safely recompute a finite current pose', async () => {
    const invalidRatios = [undefined, null, '', Number.NaN, Number.POSITIVE_INFINITY];
    for (const headAnchorRatio of invalidRatios) {
        const harness = createHarness({ reducedMotion: true });
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: 350, y: 100 });
        manager.currentModel = model;
        manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
        manager.getHeadDetectionGeometryInfo = () => {
            const anchor = model.transformPoint(150, 110);
            return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
        };
        manager.getBodyScreenRectInfo = () => {
            const waist = model.transformPoint(150, 330);
            return { rect: { centerX: waist.x, bottom: waist.y } };
        };
        harness.window.live2dManager = manager;
        const anchor = {
            kind: 'live2d-edge-peek',
            edge: 'left',
            side: 'left',
            edgeAnchorRatio: 0.5,
            facing: 'inward'
        };
        if (headAnchorRatio !== undefined) anchor.headAnchorRatio = headAnchorRatio;

        assert.equal(await harness.window.nekoLive2DPeek.restoreAnchor(anchor), true);
        const state = manager._live2DPeekState;
        assert.ok(Number.isFinite(model.x) && Number.isFinite(model.y) && Number.isFinite(model.rotation));
        assert.ok(
            Number.isFinite(state.headAnchorRatio) && state.headAnchorRatio >= 0 && state.headAnchorRatio <= 1,
            `invalid ${String(headAnchorRatio)} must recompute a safe ratio`
        );
        assert.equal(state.headAnchored, true);
        assert.equal(state.waistAnchored, false);
        const magnitude = Math.abs(state.peekRotation * 180 / Math.PI);
        assert.ok(magnitude >= 28 && magnitude <= 55, `invalid ${String(headAnchorRatio)} pose must stay bounded`);
    }
});

test('detail-less goodbye events preserve the edge anchor for later listeners', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const ratio = 0.35;
    const model = createRotatingModel({ x: 0, y: ratio * 800 - 110 });
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = model.transformPoint(150, 110);
        return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
    harness.window.live2dManager = manager;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    let receivedAnchor = null;
    harness.window.addEventListener('live2d-goodbye-click', (event) => {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
        receivedAnchor = detail.edgeAnchor || (event && event.__nekoLive2DPeekEdgeAnchor) || null;
    });
    harness.window.dispatchEvent({ type: 'live2d-goodbye-click' });

    assert.equal(receivedAnchor.kind, 'live2d-edge-peek');
    assert.equal(receivedAnchor.edge, 'left');
    assertClose(receivedAnchor.headAnchorRatio, ratio, 'detail-less goodbye head ratio');
    assert.equal(manager.isLive2DPeekActive(), false);
});

test('side rotation follows the locked smoothstep curve continuously', () => {
    const harness = createHarness();
    assert.equal(typeof harness.getLive2DPeekSideRotationMagnitude, 'function');
    const cases = [
        { ratio: 0, degrees: 55 },
        { ratio: 0.20, degrees: 55 },
        { ratio: 0.35, degrees: 50.78125 },
        { ratio: 0.50, degrees: 41.5 },
        { ratio: 0.65, degrees: 32.21875 },
        { ratio: 0.80, degrees: 28 },
        { ratio: 1, degrees: 28 }
    ];

    for (const item of cases) {
        assertClose(
            harness.getLive2DPeekSideRotationMagnitude(item.ratio),
            item.degrees,
            `ratio ${item.ratio}`
        );
    }

    for (const invalidRatio of [undefined, null, '', Number.NaN, Number.POSITIVE_INFINITY]) {
        assert.equal(
            harness.getLive2DPeekRotationDegrees({ side: 'left', verticalEdge: '' }, invalidRatio),
            60,
            `left must retain the legacy fallback for ${String(invalidRatio)}`
        );
        assert.equal(
            harness.getLive2DPeekRotationDegrees({ side: 'right', verticalEdge: '' }, invalidRatio),
            -60,
            `right must retain the legacy fallback for ${String(invalidRatio)}`
        );
    }
    assert.equal(
        harness.getLive2DPeekRotationDegrees({ side: 'left', verticalEdge: '' }, 0),
        55,
        'numeric zero is valid and clamps to the upper-pose endpoint'
    );

    let previous = harness.getLive2DPeekSideRotationMagnitude(0);
    for (let step = 1; step <= 100; step += 1) {
        const next = harness.getLive2DPeekSideRotationMagnitude(step / 100);
        assert.ok(next <= previous, `curve must be monotonic at ratio ${step / 100}`);
        assert.ok(previous - next < 1, `curve must not jump at ratio ${step / 100}`);
        previous = next;
    }
});

test('precise head anchors drive mirrored upper middle and lower side poses', async () => {
    const expectedMagnitude = (ratio) => {
        const t = Math.min(1, Math.max(0, (ratio - 0.20) / 0.60));
        const smooth = t * t * (3 - 2 * t);
        return 55 + (28 - 55) * smooth;
    };
    const cases = [
        { name: 'left-upper', side: 'left', ratio: 0.20 },
        { name: 'left-middle', side: 'left', ratio: 0.50 },
        { name: 'left-lower', side: 'left', ratio: 0.80 },
        { name: 'right-upper', side: 'right', ratio: 0.20 },
        { name: 'right-middle', side: 'right', ratio: 0.50 },
        { name: 'right-lower', side: 'right', ratio: 0.80 }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({
            x: item.side === 'left' ? 0 : 700,
            y: item.ratio * 800 - 110,
            scaleX: 1,
            width: 300,
            height: 600
        });
        manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
        manager.getHeadDetectionGeometryInfo = () => {
            const anchor = model.transformPoint(150, 110);
            return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
        };
        manager.getBodyScreenRectInfo = () => {
            const waist = model.transformPoint(150, 330);
            return { rect: { centerX: waist.x, bottom: waist.y } };
        };
        const workArea = { left: 0, top: 0, right: 1000, bottom: 800, width: 1000, height: 800 };
        const enterPromise = manager._tryApplyLive2DPeek(model, {
            edge: item.side,
            side: item.side,
            verticalEdge: '',
            geometry: model.getBounds(),
            workArea
        });
        flushNextFrame(harness);
        assert.equal(await enterPromise, true, `${item.name} should enter`);

        const state = manager._live2DPeekState;
        const expectedDegrees = expectedMagnitude(item.ratio) * (item.side === 'left' ? 1 : -1);
        assertClose(state.peekRotation * 180 / Math.PI, expectedDegrees, `${item.name} rotation`);
        assertClose(state.headAnchorRatio, item.ratio, `${item.name} stored head ratio`);
        assert.equal(state.headAnchored, true, `${item.name} should use the precise head anchor`);
        assert.equal(state.headAnchorSource, 'manager', `${item.name} should reject bounds fallback as precise`);
        assert.equal(state.waistAnchored, false, `${item.name} must not use the waist anchor`);

        const head = manager.getHeadScreenAnchor();
        const waist = manager.getBodyScreenRectInfo().rect;
        const headXRange = item.side === 'left' ? [36, 84] : [916, 964];
        assert.ok(
            head.x >= headXRange[0] && head.x <= headXRange[1],
            `${item.name} head x must remain visible, got ${head.x}`
        );
        assertClose(head.y, item.ratio * workArea.height, `${item.name} head y`, 0.001);
        assert.ok(
            item.side === 'left' ? waist.centerX <= 0 : waist.centerX >= 1000,
            `${item.name} waist should remain outside when head visibility allows it, got ${waist.centerX}`
        );
        assert.ok(state.visibleBounds && state.visibleBounds.width > 0 && state.visibleBounds.height > 0);

        model.x = state.hiddenX;
        model.y = state.hiddenY;
        model.rotation = state.peekRotation;
        model.scale.x = state.peekScaleX;
        const hiddenBounds = model.getBounds();
        assert.ok(
            item.side === 'left' ? hiddenBounds.right < 0 : hiddenBounds.left > 1000,
            `${item.name} hidden pose must be fully outside the viewport`
        );
    }
});

test('ordinary side peek keeps the legacy waist fallback without a precise manager head anchor', async () => {
    for (const side of ['left', 'right']) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: side === 'left' ? 0 : 700, y: 120 });
        manager.getBodyScreenRectInfo = () => {
            const waist = model.transformPoint(150, 330);
            return { rect: { centerX: waist.x, bottom: waist.y } };
        };
        const enterPromise = manager._tryApplyLive2DPeek(model);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);

        const state = manager._live2DPeekState;
        assert.equal(state.headAnchorSource, 'bounds-fallback');
        assert.equal(state.headAnchored, false);
        assert.equal(state.waistAnchored, true);
        assert.equal(state.headAnchorRatio, null);
        assertClose(
            Math.abs(state.peekRotation * 180 / Math.PI),
            60,
            `${side} fallback rotation`
        );
        assertClose(
            manager.getBodyScreenRectInfo().rect.centerX,
            side === 'left' ? -8 : 1008,
            `${side} fallback waist x`,
            0.001
        );
    }
});

test('ordinary side peek rejects an unreliable detected head and keeps the waist fallback', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createRotatingModel({ x: 0, y: 120 });
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = model.transformPoint(150, 110);
        return { reliableHeadRect: false, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(manager._live2DPeekState.headAnchored, false);
    assert.equal(manager._live2DPeekState.waistAnchored, true);
    assert.equal(manager._live2DPeekState.headAnchorRatio, null);
    assertClose(manager._live2DPeekState.peekRotation * 180 / Math.PI, 60, 'unreliable head fallback');
    assertClose(manager.getBodyScreenRectInfo().rect.centerX, -8, 'unreliable head waist x', 0.001);
});

test('side head visibility wins when the waist cannot be pushed outside simultaneously', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createRotatingModel({ x: 0, y: 290 });
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = model.transformPoint(150, 110);
        return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const nearWaist = model.transformPoint(150, 140);
        return { rect: { centerX: nearWaist.x, bottom: nearWaist.y } };
    };

    const enterPromise = manager._tryApplyLive2DPeek(model, {
        edge: 'left',
        side: 'left',
        verticalEdge: '',
        geometry: model.getBounds(),
        workArea: { left: 0, top: 0, right: 1000, bottom: 800, width: 1000, height: 800 }
    });
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    const head = manager.getHeadScreenAnchor();
    const waist = manager.getBodyScreenRectInfo().rect;
    assert.ok(head.x >= 36, `head must retain the 36px minimum inset, got ${head.x}`);
    assert.ok(waist.centerX > 0, 'the waist may remain visible when moving it out would crop the head');
    assert.equal(manager._live2DPeekState.headAnchored, true);
    assert.equal(manager._live2DPeekState.waistAnchored, false);
});

test('very small models stay flush with the contacted screen edge', async () => {
    const cases = [
        { edge: 'left', x: 0, y: 360, scaleX: 1 },
        { edge: 'right', x: 1000, y: 360, scaleX: -1 },
        { edge: 'top-left', x: 0, y: 0, scaleX: 1 },
        // 下角阈值跟着模型身高走：小模型也要大约一半身子出了底边才算下角。
        { edge: 'bottom-right', x: 1000, y: 796, scaleX: -1 }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({
            x: item.x,
            y: item.y,
            scaleX: item.scaleX,
            width: 8,
            height: 16
        });
        const drawableInset = 2;
        manager.getModelDrawableScreenRects = () => {
            const bounds = model.getBounds();
            return [{
                left: bounds.left + drawableInset,
                top: bounds.top + drawableInset,
                width: bounds.width - drawableInset * 2,
                height: bounds.height - drawableInset * 2
            }];
        };
        manager.getHeadScreenAnchor = () => model.transformPoint(4, 3);
        manager.getHeadDetectionGeometryInfo = () => {
            const anchor = model.transformPoint(4, 3);
            return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
        };
        manager.getBodyScreenRectInfo = () => {
            const waist = model.transformPoint(4, 10);
            return { rect: { centerX: waist.x, bottom: waist.y } };
        };

        const enterPromise = manager._tryApplyLive2DPeek(model);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true, `${item.edge} should enter`);
        assert.equal(manager._live2DPeekState.edge, item.edge);

        const drawable = manager.getModelDrawableScreenRects({ padding: 0 }, model)[0];
        const drawableRight = drawable.left + drawable.width;
        const drawableBottom = drawable.top + drawable.height;
        if (item.edge === 'left' || item.edge.endsWith('-left')) {
            assert.ok(Math.abs(drawable.left) <= 0.5, `${item.edge} drawable should touch the left edge, left=${drawable.left}`);
        }
        if (item.edge === 'right' || item.edge.endsWith('-right')) {
            assert.ok(Math.abs(drawableRight - 1000) <= 0.5, `${item.edge} drawable should touch the right edge, right=${drawableRight}`);
        }
        if (item.edge.startsWith('top')) {
            assert.ok(Math.abs(drawable.top) <= 0.5, `${item.edge} drawable should touch the top edge, top=${drawable.top}`);
        }
        if (item.edge.startsWith('bottom')) {
            assert.ok(Math.abs(drawableBottom - 800) <= 0.5, `${item.edge} drawable should touch the bottom edge, bottom=${drawableBottom}`);
        }
    }
});

test('side head ratio is relative to a non-zero work-area top', async () => {
    const harness = createHarness({ innerHeight: 800 });
    const manager = new harness.Live2DManager();
    const model = createRotatingModel({ x: 0, y: 290 });
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = model.transformPoint(150, 110);
        return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
    const workArea = { left: 0, top: 28, right: 1000, bottom: 772, width: 1000, height: 744 };

    const enterPromise = manager._tryApplyLive2DPeek(model, {
        edge: 'left',
        side: 'left',
        verticalEdge: '',
        geometry: model.getBounds(),
        workArea
    });
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    assertClose(manager._live2DPeekState.headAnchorRatio, 0.5, 'work-area-relative ratio');
    assertClose(manager._live2DPeekState.peekRotation * 180 / Math.PI, 41.5, 'work-area-relative pose');
    assertClose(manager.getHeadScreenAnchor().y, 400, 'work-area-relative head y', 0.001);
});

test('corner peeks keep the head at the corner and the body outside the matching vertical edge', async () => {
    const cases = [
        { edge: 'top-left', x: 0, y: 0, scaleX: 1, rotation: 135 },
        { edge: 'top-right', x: 1000, y: 0, scaleX: -1, rotation: -135 },
        { edge: 'bottom-left', x: 0, y: 560, scaleX: 1, rotation: 45, inwardX: -1 },
        { edge: 'bottom-right', x: 1000, y: 560, scaleX: -1, rotation: -45, inwardX: 1 }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel(item);
        manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
        manager.getBodyScreenRectInfo = () => {
            const waist = model.transformPoint(150, 330);
            return { rect: { centerX: waist.x, bottom: waist.y } };
        };

        const enterPromise = manager._tryApplyLive2DPeek(model);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true, `${item.edge} should enter`);
        assert.equal(manager._live2DPeekState.edge, item.edge);
        assert.equal(model.rotation, item.rotation * Math.PI / 180);

        const head = manager.getHeadScreenAnchor();
        const expectedHeadXRange = item.edge.endsWith('-left')
            ? [48, 84]
            : [916, 952];
        assert.ok(
            head.x >= expectedHeadXRange[0] && head.x <= expectedHeadXRange[1],
            `${item.edge} head should sit just inside the side edge, got ${head.x}`
        );

        if (item.edge.startsWith('top-')) {
            const lowerBody = model.transformPoint(150, 560);
            assert.ok(head.y >= 36 && head.y <= 64, `${item.edge} head should sit just below the top edge`);
            assert.ok(lowerBody.y < head.y, `${item.edge} body should stay above the head`);
            assert.ok(lowerBody.y < 0, `${item.edge} body should stay outside above the viewport`);
        } else {
            const lowerBody = model.transformPoint(150, 560);
            assert.ok(head.y >= 736 && head.y <= 764, `${item.edge} head should sit just above the bottom edge`);
            assert.ok(lowerBody.y > head.y, `${item.edge} body should stay below the head`);
            assert.ok(lowerBody.y > 800, `${item.edge} body should stay outside below the viewport`);
        }
    }
});

test('semantic corner anchor restores the model to the same corner', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createRotatingModel({ x: 0, y: 0, scaleX: 1 });
    manager.currentModel = model;
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
    harness.window.live2dManager = manager;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    const anchor = harness.window.nekoLive2DPeek.captureRestoreAnchor();
    assert.equal(anchor.edge, 'top-left');

    manager.clearLive2DPeek('widget-mode-disabled');
    model.x = 350;
    model.y = 100;
    const restorePromise = harness.window.nekoLive2DPeek.restoreAnchor(anchor);
    flushNextFrame(harness);
    assert.equal(await restorePromise, true);
    assert.equal(manager._live2DPeekState.edge, 'top-left');
    assert.equal(model.rotation, 135 * Math.PI / 180);
});

test('corner peeks fall back to model transforms when no head anchor is available', async () => {
    const cases = [
        { edge: 'top-left', y: 0, headYRange: [36, 64], bodyOutside: (bodyY) => bodyY < 0 },
        { edge: 'bottom-left', y: 560, headYRange: [736, 764], bodyOutside: (bodyY) => bodyY > 800 }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: 0, y: item.y, scaleX: 1 });

        const enterPromise = manager._tryApplyLive2DPeek(model);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);

        const estimatedHead = model.transformPoint(150, 600 * 0.24);
        const lowerBody = model.transformPoint(150, 560);
        assert.equal(manager._live2DPeekState.edge, item.edge);
        assert.equal(manager._live2DPeekState.headAnchorSource, 'bounds-fallback');
        assert.ok(estimatedHead.x >= 48 && estimatedHead.x <= 84, `fallback head x should remain visible, got ${estimatedHead.x}`);
        assert.ok(
            estimatedHead.y >= item.headYRange[0] && estimatedHead.y <= item.headYRange[1],
            `${item.edge} fallback head y should remain visible, got ${estimatedHead.y}`
        );
        assert.ok(item.bodyOutside(lowerBody.y), `${item.edge} fallback should keep the lower body outside the viewport`);
    }
});

test('side-only reliable detection metadata does not change corner bounds fallback', async () => {
    const cases = [
        { edge: 'top-left', y: 0, rotation: 135, headYRange: [36, 64] },
        { edge: 'bottom-left', y: 560, rotation: 45, headYRange: [736, 764] }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: 0, y: item.y, scaleX: 1 });
        manager.getHeadScreenAnchor = () => null;
        manager.getHeadDetectionGeometryInfo = () => {
            const anchor = model.transformPoint(150, 110);
            return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
        };

        const enterPromise = manager._tryApplyLive2DPeek(model);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);

        const estimatedHead = model.transformPoint(150, 600 * 0.24);
        assert.equal(manager._live2DPeekState.edge, item.edge);
        assert.equal(manager._live2DPeekState.headAnchorSource, 'bounds-fallback');
        assertClose(model.rotation * 180 / Math.PI, item.rotation, `${item.edge} rotation`);
        assert.ok(estimatedHead.x >= 48 && estimatedHead.x <= 84);
        assert.ok(estimatedHead.y >= item.headYRange[0] && estimatedHead.y <= item.headYRange[1]);
    }
});

test('macOS top corners trigger at the current display work-area top', async () => {
    const cases = [
        { edge: 'top-left', x: 0, scaleX: 1, rotation: 135 },
        { edge: 'top-right', x: 1000, scaleX: -1, rotation: -135 }
    ];

    for (const item of cases) {
        const harness = createHarness({
            platform: 'darwin',
            currentDisplay: {
                screenX: 0,
                screenY: 0,
                width: 1000,
                height: 800,
                workArea: { x: 0, y: 28, width: 1000, height: 744 }
            }
        });
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: item.x, y: 28, scaleX: item.scaleX });
        manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
        manager.getBodyScreenRectInfo = () => {
            const waist = model.transformPoint(150, 330);
            return { rect: { centerX: waist.x, bottom: waist.y } };
        };

        const enterPromise = manager._tryApplyLive2DPeek(model);
        await waitForQueuedFrame(harness);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);
        assert.equal(manager._live2DPeekState.edge, item.edge);
        assert.equal(model.rotation, item.rotation * Math.PI / 180);
    }
});

test('macOS panel origin below the menu bar still maps the work-area edge into renderer space', async () => {
    const harness = createHarness({
        platform: 'darwin',
        currentDisplay: {
            screenX: 0,
            screenY: 25,
            width: 1000,
            height: 800,
            bounds: { x: 0, y: 0, width: 1000, height: 800 },
            workArea: { x: 0, y: 25, width: 1000, height: 744 }
        }
    });
    const manager = new harness.Live2DManager();
    const model = createRotatingModel({ x: 0, y: 0, scaleX: 1 });
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };

    const enterPromise = manager._tryApplyLive2DPeek(model);
    await waitForQueuedFrame(harness);
    flushNextFrame(harness);

    assert.equal(await enterPromise, true);
    assert.equal(manager._live2DPeekState.edge, 'top-left');
    assertClose(model.rotation * 180 / Math.PI, 135, 'top-left rotation');
    // 工作区顶部 (y=25) 减去窗口原点 (screenY=25) 应映射到本地 y=0；
    // 如果忽略窗口原点，头部会整体下移 25px。
    const head = model.transformPoint(150, 110);
    assert.ok(head.y >= 36 && head.y <= 64, `head should sit at local top, got ${head.y}`);
});

test('Windows bottom corners trigger at the current display work-area bottom', async () => {
    const cases = [
        { edge: 'bottom-left', x: 0, scaleX: 1, rotation: 45 },
        { edge: 'bottom-right', x: 1000, scaleX: -1, rotation: -45 }
    ];

    for (const item of cases) {
        const harness = createHarness({
            innerHeight: 1440,
            platform: 'windows',
            currentDisplay: {
                screenX: 0,
                screenY: 0,
                width: 1000,
                height: 1440,
                workArea: { x: 0, y: 0, width: 1000, height: 1392 }
            }
        });
        const manager = new harness.Live2DManager();
        // 矮模型拖到大约一半身子越过任务栏上沿（工作区底边 1392），头离这条边
        // 72px，在按身高算的下角区（300 * 0.26 = 78px）以内；按屏幕底边 1440 算则不在。
        const model = createRotatingModel({ x: item.x, y: 1210, height: 300, scaleX: item.scaleX });
        manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
        manager.getBodyScreenRectInfo = () => {
            const waist = model.transformPoint(150, 180);
            return { rect: { centerX: waist.x, bottom: waist.y } };
        };

        const enterPromise = manager._tryApplyLive2DPeek(model);
        await waitForQueuedFrame(harness);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);
        assert.equal(manager._live2DPeekState.edge, item.edge);
        assert.equal(model.rotation, item.rotation * Math.PI / 180);
    }
});

test('clearing during enter animation prevents stale peek writeback', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });

    const promise = manager._tryApplyLive2DPeek(model);
    assert.equal(manager.isLive2DPeekActive(), true);
    manager.clearLive2DPeek('widget-mode-disabled');

    flushNextFrame(harness);
    const entered = await promise;

    assert.equal(entered, false);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(model.x, 0);
    assert.equal(model.y, 120);
    assert.equal(model.rotation, 0);
    assert.equal(model.scale.x, 1);
    assert.equal(harness.bodyClasses.has('neko-live2d-peek'), false);
});

test('right edge peek faces inward and restores original transform', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 520, y: 100 });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    assert.equal(model.x, 890);
    assert.equal(model.y, 100);
    assert.equal(model.rotation, -60 * Math.PI / 180);
    assert.equal(model.scale.x, 1);

    const restorePromise = manager.restoreLive2DPeek('click-restore');
    flushNextFrame(harness);
    assert.equal(await restorePromise, true);

    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(model.x, 520);
    assert.equal(model.y, 100);
    assert.equal(model.rotation, 0);
    assert.equal(model.scale.x, 1);
    assert.equal(harness.bodyClasses.has('neko-live2d-peek'), false);
});

test('edge peek uses renderer screen bounds when canvas differs from window viewport', async () => {
    const harness = createHarness({ innerWidth: 1280, innerHeight: 720 });
    const manager = new harness.Live2DManager();
    manager.pixi_app = {
        renderer: {
            screen: { width: 1080, height: 720 }
        }
    };
    const model = createModel({ x: 580, y: 100 });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    assert.equal(model.x, 970);
    assert.equal(model.rotation, -60 * Math.PI / 180);
    assert.equal(model.scale.x, 1);
    assert.deepEqual(JSON.parse(JSON.stringify(manager._live2DPeekState.visibleBounds)), {
        left: 970,
        right: 1080,
        top: 100,
        bottom: 700,
        width: 110,
        height: 600,
        centerX: 1025,
        centerY: 400
    });
});

test('normal snap uses renderer screen bounds before edge peek stores its base position', async () => {
    const harness = createHarness({ innerWidth: 1280, innerHeight: 720 });
    const manager = new harness.Live2DManager();
    manager.pixi_app = {
        renderer: {
            screen: { width: 1080, height: 720 }
        }
    };
    const model = createModel({ x: 1180, y: 100, width: 300, height: 500 });

    const snap = await manager._checkSnapRequired(model);

    assert.equal(snap.targetX, 775);
    assert.equal(snap.targetY, 100);
    assert.equal(snap.overflow.right, 400);
});

test('normal snap supports all four edges and all four corners', async () => {
    const cases = [
        { name: 'left', x: -450, y: 100, targetX: 5, targetY: 100 },
        { name: 'right', x: 950, y: 100, targetX: 495, targetY: 100 },
        { name: 'top', x: 250, y: -550, targetX: 250, targetY: 5 },
        { name: 'bottom', x: 250, y: 750, targetX: 250, targetY: 195 },
        { name: 'top-left', x: -450, y: -550, targetX: 5, targetY: 5 },
        { name: 'top-right', x: 950, y: -550, targetX: 495, targetY: 5 },
        { name: 'bottom-left', x: -450, y: 750, targetX: 5, targetY: 195 },
        { name: 'bottom-right', x: 950, y: 750, targetX: 495, targetY: 195 }
    ];

    for (const item of cases) {
        const harness = createHarness();
        const manager = new harness.Live2DManager();
        const model = createModel({ x: item.x, y: item.y });
        const snap = await manager._checkSnapRequired(model);
        assert.ok(snap, `${item.name} should snap`);
        assert.equal(snap.targetX, item.targetX, `${item.name} targetX`);
        assert.equal(snap.targetY, item.targetY, `${item.name} targetY`);
    }
});

test('drag-style clear exits peek without restoring position but restores transform', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0, y: 120 });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(model.x, -390);

    manager.clearLive2DPeek('drag-start', { restore: false });

    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(model.x, -390);
    assert.equal(model.y, 120);
    assert.equal(model.rotation, 0);
    assert.equal(model.scale.x, 1);
});

test('edge peek overrides important toolbar visibility and restores the previous inline styles', async () => {
    const floatingStyle = createInlineStyle({
        display: { value: 'flex', priority: 'important' },
        'pointer-events': { value: 'auto', priority: 'important' }
    });
    const lockStyle = createInlineStyle({
        display: { value: 'block', priority: '' }
    });
    const harness = createHarness({
        controls: {
            'live2d-floating-buttons': { style: floatingStyle },
            'live2d-lock-icon': { style: lockStyle }
        }
    });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0, y: 120 });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    assert.equal(floatingStyle.getPropertyValue('display'), 'none');
    assert.equal(floatingStyle.getPropertyPriority('display'), 'important');
    assert.equal(lockStyle.getPropertyValue('display'), 'none');
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    manager.clearLive2DPeek('drag-start', { restore: false });

    assert.equal(floatingStyle.getPropertyValue('display'), 'flex');
    assert.equal(floatingStyle.getPropertyPriority('display'), 'important');
    assert.equal(floatingStyle.getPropertyValue('pointer-events'), 'auto');
    assert.equal(floatingStyle.getPropertyPriority('pointer-events'), 'important');
    assert.equal(lockStyle.getPropertyValue('display'), 'block');
    assert.equal(lockStyle.getPropertyValue('pointer-events'), '');
});

test('edge peek only triggers while Widget Mode is enabled', async () => {
    const harness = createHarness({ widgetModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0, y: 120 });

    const entered = await manager._tryApplyLive2DPeek(model);

    assert.equal(entered, false);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(harness.rafQueue.length, 0);
    assert.equal(model.x, 0);
    assert.equal(model.y, 120);
});

test('Widget Mode disabled event restores active edge peek to its base position', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    harness.window.live2dManager = manager;
    const model = createModel({ x: 0, y: 120 });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(model.x, -390);

    harness.window.dispatchEvent({
        type: 'neko:widget-mode-state-changed',
        detail: { enabled: false }
    });

    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(model.x, 0);
    assert.equal(model.y, 120);
    assert.equal(model.rotation, 0);
    assert.equal(model.scale.x, 1);
    assert.equal(harness.bodyClasses.has('neko-live2d-peek'), false);
});

test('restoreAnchor leaves the model untouched while Widget Mode is disabled', async () => {
    const harness = createHarness({ widgetModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createRotatingModel({ x: 0, y: 0, scaleX: 1 });
    manager.currentModel = model;
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
    harness.window.live2dManager = manager;

    // 猫形态期间用户关掉 Widget 模式后，return 仍残留探身锚点。restore 必须在
    // 触碰模型坐标之前先拒绝，否则 _tryApplyLive2DPeek 会在对齐边缘后才因
    // isLive2DPeekEnabled() 失败，把模型留在陈旧边缘位置。
    const anchor = {
        kind: 'live2d-edge-peek',
        edge: 'left',
        side: 'left',
        edgeAnchorRatio: 0.5,
        facing: 'inward'
    };
    model.x = 350;
    model.y = 100;
    const beforeX = model.x;
    const beforeY = model.y;

    const restored = await harness.window.nekoLive2DPeek.restoreAnchor(anchor);

    assert.equal(restored, false);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(model.x, beforeX);
    assert.equal(model.y, beforeY);
});

test('top and bottom edges alone do not trigger edge peek', async () => {
    const topHarness = createHarness();
    const topManager = new topHarness.Live2DManager();
    const topModel = createModel({ x: 250, y: 0 });

    assert.equal(await topManager._tryApplyLive2DPeek(topModel), false);
    assert.equal(topManager.isLive2DPeekActive(), false);
    assert.equal(topHarness.rafQueue.length, 0);

    const bottomHarness = createHarness();
    const bottomManager = new bottomHarness.Live2DManager();
    const bottomModel = createModel({ x: 250, y: 200, height: 600 });

    assert.equal(await bottomManager._tryApplyLive2DPeek(bottomModel), false);
    assert.equal(bottomManager.isLive2DPeekActive(), false);
    assert.equal(bottomHarness.rafQueue.length, 0);
});

test('visible reveal width is clamped between 96 and 180 pixels', async () => {
    const narrowHarness = createHarness();
    const narrowManager = new narrowHarness.Live2DManager();
    const narrowModel = createModel({ x: 0, width: 300 });

    const narrowPromise = narrowManager._tryApplyLive2DPeek(narrowModel);
    flushNextFrame(narrowHarness);
    assert.equal(await narrowPromise, true);
    assert.equal(narrowManager._live2DPeekState.visibleBounds.width, 96);
    assert.equal(narrowModel.x, -204);

    const wideHarness = createHarness();
    const wideManager = new wideHarness.Live2DManager();
    const wideModel = createModel({ x: 0, width: 1200 });

    const widePromise = wideManager._tryApplyLive2DPeek(wideModel);
    flushNextFrame(wideHarness);
    assert.equal(await widePromise, true);
    assert.equal(wideManager._live2DPeekState.visibleBounds.width, 180);
});

test('core model screen bounds reports viewport intersection while edge peek is active', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: -390, y: 120, width: 500, height: 600 });
    manager.currentModel = model;

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelScreenBounds())), {
        left: -390,
        right: 110,
        top: 120,
        bottom: 720,
        width: 500,
        height: 600,
        centerX: -140,
        centerY: 420
    });

    manager._live2DPeekState = {
        active: true,
        model
    };

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelScreenBounds())), {
        left: 0,
        right: 110,
        top: 120,
        bottom: 720,
        width: 110,
        height: 600,
        centerX: 55,
        centerY: 420
    });
});

test('core edge peek screen bounds use renderer screen instead of wider window', () => {
    const harness = createCoreHarness({ innerWidth: 1280, innerHeight: 720 });
    const manager = new harness.Live2DManager();
    manager.pixi_app = {
        renderer: {
            screen: { width: 1080, height: 720 }
        }
    };
    const model = createModel({ x: 970, y: 100, width: 500, height: 600 });
    manager.currentModel = model;
    manager._live2DPeekState = {
        active: true,
        model
    };

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelScreenBounds())), {
        left: 970,
        right: 1080,
        top: 100,
        bottom: 700,
        width: 110,
        height: 600,
        centerX: 1025,
        centerY: 400
    });
});

async function createPeekResizeHarness({ preview = false, fetch } = {}) {
    const { window, Live2DManager } = createCoreHarness({
        innerWidth: preview ? 1200 : 1706,
        innerHeight: preview ? 760 : 1066,
        bodyClasses: new Set(preview ? ['model-manager-page'] : []),
        fetch,
        elementsById: { canvas: { style: {} }, host: { style: {} } }
    });
    window.__NEKO_IS_ELECTRON_PET__ = !preview;
    window.screen = preview ? { width: 1920, height: 1080 } : { width: 1707, height: 1067 };
    window.devicePixelRatio = 1.5;
    window.PIXI.Application = class {
        constructor({ width, height, resolution }) {
            this.stage = {};
            this.ticker = { start() {}, stop() {} };
            this.renderer = {
                resolution,
                resize(w, h) {
                    // PIXI rounds the backing buffer to whole device pixels.
                    this.screen = {
                        width: Math.round(w * this.resolution) / this.resolution,
                        height: Math.round(h * this.resolution) / this.resolution
                    };
                }
            };
            this.renderer.resize(width, height);
        }
    };
    const manager = new Live2DManager();
    manager._startIdleFpsGovernor = () => {};
    await manager.initPIXI('canvas', 'host');
    manager.currentModel = createModel();
    const clears = [];
    manager.isLive2DPeekActive = () => clears.length === 0;
    manager.clearLive2DPeek = reason => clears.push(reason);
    return { window, manager, clears };
}

test('windowed model manager preserves desktop placement on load, resize and save', async () => {
    let saved;
    const { window, manager } = await createPeekResizeHarness({
        preview: true,
        fetch: async (_, request) => {
            saved = JSON.parse(request.body);
            return { ok: true, json: async () => ({ success: true }) };
        }
    });
    const { Live2DManager } = createHarness({ innerWidth: 1200, innerHeight: 760 });
    const modelSource = fs.readFileSync(path.join(projectRoot, 'static/live2d/live2d-model.js'), 'utf8');
    const start = modelSource.indexOf('Live2DManager.prototype.applyModelSettings =');
    vm.runInNewContext(modelSource.slice(start, modelSource.indexOf('\n};', start) + 3),
        { Live2DManager, window, MODEL_PREFERENCES: { SCALE_MIN: 0.01 } });
    const model = manager.currentModel;
    model.width = 500;
    model.height = 600;
    model.anchor = { set() {} };
    model.scale.set = function (x, y = x) { this.x = x; this.y = y; };
    const apply = preferences => Live2DManager.prototype.applyModelSettings.call(manager, model, { preferences });
    apply(null);
    assert.equal(model.scale.x, 1080 * 0.75 / 7000);
    assert.equal(model.x, 1920 - 0.35 * model.width);
    const position = { x: 1744, y: 700 };
    const scale = { x: 0.1, y: 0.1 };
    apply({ position, scale, viewport: window.screen });
    assert.equal(await Live2DManager.prototype._checkSnapRequired.call(manager, model), null);
    window.innerWidth = 1000;
    window.innerHeight = 700;
    manager._screenChangeHandler();
    assert.equal(manager.pixi_app.renderer.screen.width, 1920);
    await manager.saveUserPreferences('cat.model3.json', { x: model.x, y: model.y }, model.scale);
    assert.deepEqual(saved.position, position);
    assert.deepEqual(saved.scale, scale);
});

async function createResizeSaveHarness() {
    const { window, manager } = await createPeekResizeHarness();
    const interaction = createHarness({ timers: { setTimeout: fn => fn, clearTimeout() {} } });
    manager._debouncedSnapCheck = interaction.Live2DManager.prototype._debouncedSnapCheck;
    manager._savePositionAfterInteraction = interaction.Live2DManager.prototype._savePositionAfterInteraction;
    manager._checkAndPerformSnap = async () => false;
    manager._lastLoadedModelPath = 'peek.model3.json';
    const model = manager.currentModel;
    manager.pixi_app.renderer.resize(1200, 900);
    model.x = 600;
    model.y = 360;
    model.scale.x = model.scale.y = 1.08;
    const lookups = [];
    interaction.window.electronScreen = { getCurrentDisplay: () => new Promise(resolve => lookups.push(resolve)) };
    const saves = [];
    manager.saveUserPreferences = async (_, position, scale, params, display, viewport) => {
        saves.push([position.x, position.y, scale.x, scale.y, viewport.width, viewport.height]);
        return true;
    };
    const resize = () => {
        window.innerWidth = 1000;
        window.innerHeight = 750;
        manager._screenChangeHandler();
    };
    const handoff = () => interaction.flushLive2DWheelSave(manager, model);
    return { manager, model, lookups, saves, resize, handoff };
}

for (const wheel of [true, false]) {
    test(`overlapping display lookups resize each position independently (wheel: ${wheel})`, async () => {
        const { manager, model, lookups, saves, resize } = await createResizeSaveHarness();
        if (wheel) manager._debouncedSnapCheck();
        const first = manager._savePositionAfterInteraction();
        model.x = 840;
        model.scale.x = model.scale.y = 1.2;
        let current = true;
        const second = manager._savePositionAfterInteraction({ isCurrentSettlement: () => current });
        resize();
        lookups[0](null);
        await first;
        current = false;
        lookups[1](null);
        await second;
        assert.equal(manager._live2DPositionLookups.size, 0);
        const expectedScale = 1.08 * (1000 / 1200);
        assert.deepEqual(saves, [[500, 300, expectedScale, expectedScale, 1000, 750]]);
    });
}

for (const phase of ['debounce', 'display lookup', 'handoff']) {
    test(`a real resize during wheel ${phase} keeps saved coordinates and scale in the resized viewport`, async () => {
        const { manager, model, lookups, saves, resize, handoff } = await createResizeSaveHarness();
        manager._debouncedSnapCheck();
        if (phase === 'display lookup') void manager._snapCheckTimer();
        if (phase === 'handoff') handoff();
        await new Promise(resolve => setImmediate(resolve));
        resize();
        assert.deepEqual([model.x, model.y], [500, 300]);
        if (phase === 'debounce') handoff();
        lookups[0](null);
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(saves, [[500, 300, model.scale.x, model.scale.y, 1000, 750]]);
        assertClose(model.scale.x, 0.9, 'resized scale');
    });
}

for (const phase of ['prepare', 'commit']) {
    test(`power-saving peek survives the first resize during ${phase} and release at 150% DPI`, async () => {
        const { window, manager, clears } = await createPeekResizeHarness();
        const scale = manager.currentModel.scale.x;
        const crop = { enabled: true, virtualBounds: window.screen, cropPhase: phase };
        window.__nekoNiriPetPhysicalCrop = {
            getLayoutState: () => crop,
            getState: () => phase === 'prepare' ? null : crop
        };
        window.innerWidth = 1707;
        window.innerHeight = 1067;
        manager._screenChangeHandler();
        assert.deepEqual(clears, []);

        delete window.__nekoNiriPetPhysicalCrop;
        window.innerWidth = 1706;
        window.innerHeight = 1066;
        manager._screenChangeHandler();
        assert.deepEqual(clears, []);
        assert.equal(manager.currentModel.scale.x, scale);

        // A real resize without a crop must still invalidate the anchor.
        window.innerWidth -= 1;
        manager._screenChangeHandler();
        assert.equal(clears.length, 1);
        assert.match(clears[0], /^viewport-changed:/);
    });
}

for (const change of ['screen width', 'screen height', 'device pixel ratio']) {
    test(`a 1 CSS px crop resize still updates the renderer when ${change} changes`, async () => {
        const { window, manager, clears } = await createPeekResizeHarness();
        const renderer = manager.pixi_app.renderer;
        const virtualBounds = { width: window.innerWidth - 1, height: window.innerHeight };
        window.__nekoNiriPetPhysicalCrop = { getLayoutState: () => ({ enabled: true, virtualBounds }) };
        window.innerWidth--;
        if (change === 'screen width') window.screen.width++;
        if (change === 'screen height') window.screen.height++;
        if (change === 'device pixel ratio') window.devicePixelRatio = 1.25;
        assert.equal(renderer.resolution, 1.5);
        const previousWidth = renderer.screen.width;
        manager._screenChangeHandler();
        const resolution = change === 'device pixel ratio' ? 1.25 : 1.5;
        assert.equal(renderer.resolution, resolution);
        assert.notEqual(renderer.screen.width, previousWidth);
        assertClose(renderer.screen.width, Math.round(virtualBounds.width * resolution) / resolution, 'resized width');
        // The crop still owns the virtual viewport, so resizing must preserve the peek anchor.
        assert.deepEqual(clears, []);
    });
}

test('peek layout follows prepare and release before the pointer crop commits', () => {
    const { window, getLive2DPeekViewport } = createHarness({ innerWidth: 260, innerHeight: 480 });
    const crop = { enabled: true, virtualBounds: { width: 1706, height: 1066 } };
    window.__nekoNiriPetPhysicalCrop = { getLayoutState: () => crop, getState: () => null };
    assert.equal(getLive2DPeekViewport().width, 1706);
    window.__nekoNiriPetPhysicalCrop = { getLayoutState: () => null, getState: () => crop };
    assert.equal(getLive2DPeekViewport().width, 260);
});

test('Niri edge peek viewport stays virtual while the physical crop renderer changes size', () => {
    const physicalCropState = {
        enabled: true,
        virtualBounds: { x: 0, y: 0, width: 1280, height: 720 },
        cropBounds: { x: 972, y: 576, width: 276, height: 300 }
    };
    const interactionHarness = createHarness({
        innerWidth: 1280,
        innerHeight: 720,
        physicalCropState
    });
    const interactionManager = new interactionHarness.Live2DManager();
    interactionManager.pixi_app = {
        renderer: {
            screen: { width: 276, height: 300 }
        }
    };

    assert.deepEqual(
        JSON.parse(JSON.stringify(interactionHarness.getLive2DPeekViewport(null, interactionManager))),
        { left: 0, top: 0, right: 1280, bottom: 720, width: 1280, height: 720 }
    );

    interactionManager.pixi_app.renderer.screen = { width: 600, height: 684 };
    assert.deepEqual(
        JSON.parse(JSON.stringify(interactionHarness.getLive2DPeekViewport(null, interactionManager))),
        { left: 0, top: 0, right: 1280, bottom: 720, width: 1280, height: 720 }
    );

    const coreHarness = createCoreHarness({
        innerWidth: 1280,
        innerHeight: 720,
        physicalCropState
    });
    const coreManager = new coreHarness.Live2DManager();
    coreManager.pixi_app = {
        renderer: {
            screen: { width: 276, height: 300 }
        }
    };
    const model = createModel({ x: 1150, y: 100, width: 500, height: 600 });
    coreManager.currentModel = model;
    coreManager._live2DPeekState = {
        active: true,
        model
    };
    const expectedBounds = {
        left: 1150,
        right: 1280,
        top: 100,
        bottom: 700,
        width: 130,
        height: 600,
        centerX: 1215,
        centerY: 400
    };

    assert.deepEqual(
        JSON.parse(JSON.stringify(coreManager.getModelScreenBounds())),
        expectedBounds
    );

    physicalCropState.cropBounds = { x: 900, y: 360, width: 600, height: 684 };
    coreManager.pixi_app.renderer.screen = { width: 600, height: 684 };
    assert.deepEqual(
        JSON.parse(JSON.stringify(coreManager.getModelScreenBounds())),
        expectedBounds
    );
});

test('core model input regions preserve asymmetric drawable geometry before viewport clipping', () => {
    const harness = createCoreHarness({ innerWidth: 1920, innerHeight: 1200 });
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    manager.pixi_app = {
        renderer: {
            screen: { width: 1920, height: 1200 }
        }
    };
    manager.getModelScreenBounds = () => ({
        left: 1600,
        right: 1940,
        top: 200,
        bottom: 900,
        width: 340,
        height: 700,
        centerX: 1770,
        centerY: 550
    });
    manager._getRenderableDrawableScreenRects = () => [
        {
            left: 1810,
            right: 1940,
            top: 310,
            bottom: 820,
            width: 130,
            height: 510,
            centerX: 1875,
            centerY: 565
        },
        {
            left: 1935,
            right: 1970,
            top: 420,
            bottom: 500,
            width: 35,
            height: 80,
            centerX: 1952.5,
            centerY: 460
        }
    ];

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects({ padding: 8 }))), [
        {
            left: 1802,
            right: 1920,
            top: 302,
            bottom: 828,
            width: 118,
            height: 526,
            centerX: 1861,
            centerY: 565
        }
    ]);
});

test('core model input regions return empty when drawable geometry is unavailable', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    manager.getModelScreenBounds = () => ({
        left: 100,
        right: 500,
        top: 100,
        bottom: 700,
        width: 400,
        height: 600
    });
    manager._getRenderableDrawableScreenRects = () => [];

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
});

test('core model input regions stay empty while edge peek is hiding or hidden', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    manager._getRenderableDrawableScreenRects = () => {
        throw new Error('hidden edge peek must not calculate drawable geometry');
    };

    for (const phase of ['hiding', 'hidden']) {
        manager._live2DPeekState = { active: true, phase };
        assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
    }
});

test('core model input regions stay empty until interaction is ready', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    manager._getRenderableDrawableScreenRects = () => {
        throw new Error('loading model must not calculate drawable geometry');
    };

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
});

test('core model input regions stay empty when the model surface is hidden or non-interactive', () => {
    const containerClasses = new Set(['minimized']);
    const bodyClasses = new Set();
    const container = {
        classList: { contains: (name) => containerClasses.has(name) },
        style: {},
        getAttribute: () => null
    };
    const canvas = {
        classList: { contains: () => false },
        style: {},
        getAttribute: () => null
    };
    const harness = createCoreHarness({
        elementsById: {
            'live2d-container': container,
            'live2d-canvas': canvas
        },
        bodyClasses,
        getComputedStyle: (element) => {
            if (bodyClasses.has('neko-game-active')) {
                return { ...element.style, display: 'none' };
            }
            if (bodyClasses.has('yui-guide-live2d-preparing')) {
                return { ...element.style, opacity: '0', pointerEvents: 'none' };
            }
            return {
                ...element.style,
                transform: element.style.transform || 'matrix(1, 0, 0, 1, 0, 0)'
            };
        }
    });
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    manager._getRenderableDrawableScreenRects = () => {
        throw new Error('hidden model must not calculate drawable geometry');
    };

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
    containerClasses.clear();
    canvas.style.pointerEvents = 'none';
    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
    canvas.style.pointerEvents = '';
    for (const bodyClass of [
        'neko-main-ui-hidden-by-model-manager',
        'neko-model-hidden-by-manager-overlap'
    ]) {
        bodyClasses.clear();
        bodyClasses.add(bodyClass);
        assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
    }
    for (const bodyClass of [
        'neko-game-active',
        'yui-guide-live2d-preparing'
    ]) {
        bodyClasses.clear();
        bodyClasses.add(bodyClass);
        assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
    }
    bodyClasses.clear();
    harness.window._nekoModelReturnEnterContainer = container;
    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
    harness.window._nekoModelReturnEnterContainer = null;
    container.style.transform = 'translate3d(8px, 0, 0)';
    harness.window._nekoAvatarPerformanceFrameContainer = container;
    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects())), []);
    container.style.transform = '';
    assert.equal(manager._isModelInputRegionInteractive(), true);
    assert.equal(harness.window._nekoAvatarPerformanceFrameContainer, null);
});

test('performance frame session markers clear on restore and remain for committed transforms', () => {
    const container = {
        style: {
            transform: '',
            transition: '',
            transformOrigin: '',
            opacity: '',
            willChange: ''
        }
    };
    const replacementContainer = {
        style: {
            transform: '',
            transition: '',
            transformOrigin: '',
            opacity: '',
            willChange: ''
        }
    };
    let currentContainer = container;
    const context = {
        console, AbortController,
        document: {
            getElementById: (id) => id === 'live2d-container' ? container : null
        },
        window: {
            performance: { now: () => 0 },
            matchMedia: () => ({ matches: false }),
            requestAnimationFrame: () => 1,
            cancelAnimationFrame: () => {},
            setTimeout, AbortController
        }
    };
    context.globalThis = context;
    vm.runInNewContext(
        fs.readFileSync(performanceStagePath, 'utf8'),
        context,
        { filename: performanceStagePath }
    );

    const driver = context.window.AvatarPerformance.createLive2DDriver({
        managerResolver: () => null,
        containerResolver: () => currentContainer
    });
    const stage = context.window.AvatarPerformance.createStage({ driver });
    const session = stage.acquire('input-region-test', { capabilities: ['frame'] });

    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, container);
    assert.equal(stage.release(session.id, 'test-complete'), true);
    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, null);

    const committedSession = stage.acquire('committed-frame-test', { capabilities: ['frame'] });
    driver.applyFrame({ x: 12, y: 0, scale: 1, rotate: 0, opacity: '' }, committedSession);
    assert.equal(stage.commitCurrentFrameAsBaseline(committedSession.id), true);
    assert.equal(stage.release(committedSession.id, 'commit-complete'), true);
    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, container);

    container.style.transform = '';
    const clearedSession = stage.acquire('externally-cleared-transform-test', { capabilities: ['motion'] });
    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, null);
    assert.equal(stage.release(clearedSession.id, 'external-transform-cleared'), true);

    const fullTurnSession = stage.acquire('full-turn-frame-test', { capabilities: ['frame'] });
    driver.applyFrame({ x: 0, y: 0, scale: 1, rotate: 360, opacity: '' }, fullTurnSession);
    assert.equal(stage.commitCurrentFrameAsBaseline(fullTurnSession.id), true);
    assert.equal(stage.release(fullTurnSession.id, 'full-turn-committed'), true);
    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, null);

    container.style.transform = '';
    const roundedIdentitySession = stage.acquire('rounded-identity-frame-test', { capabilities: ['frame'] });
    driver.applyFrame({ x: 0.002, y: 0, scale: 1, rotate: 0, opacity: '' }, roundedIdentitySession);
    assert.match(container.style.transform, /translate3d\(0\.00px, 0\.00px, 0\)/);
    assert.equal(stage.commitCurrentFrameAsBaseline(roundedIdentitySession.id), true);
    assert.equal(stage.release(roundedIdentitySession.id, 'rounded-identity-committed'), true);
    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, null);

    const replacedSession = stage.acquire('replaced-container-test', { capabilities: ['frame'] });
    driver.applyFrame({ x: 8, y: 0, scale: 1, rotate: 0, opacity: '' }, replacedSession);
    currentContainer = replacementContainer;
    assert.equal(stage.release(replacedSession.id, 'container-replaced'), true);
    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, null);
    assert.equal(replacementContainer.style.transform, '');

    const removedSession = stage.acquire('removed-container-test', { capabilities: ['frame'] });
    driver.applyFrame({ x: 6, y: 0, scale: 1, rotate: 0, opacity: '' }, removedSession);
    currentContainer = null;
    assert.equal(stage.release(removedSession.id, 'container-removed'), true);
    assert.equal(context.window._nekoAvatarPerformanceFrameContainer, null);
});

test('core model input regions clamp padding to the supported 0-32 range', () => {
    const harness = createCoreHarness({ innerWidth: 1000, innerHeight: 1000 });
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    manager.pixi_app = {
        renderer: {
            screen: { width: 1000, height: 1000 }
        }
    };
    manager.getModelScreenBounds = () => ({
        left: 400,
        right: 500,
        top: 400,
        bottom: 500,
        width: 100,
        height: 100,
        centerX: 450,
        centerY: 450
    });
    manager._getRenderableDrawableScreenRects = () => [
        {
            left: 400,
            right: 500,
            top: 400,
            bottom: 500,
            width: 100,
            height: 100,
            centerX: 450,
            centerY: 450
        }
    ];

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects({ padding: 100 }))), [
        {
            left: 368,
            right: 532,
            top: 368,
            bottom: 532,
            width: 164,
            height: 164,
            centerX: 450,
            centerY: 450
        }
    ]);
    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects({ padding: -5 }))), [
        {
            left: 400,
            right: 500,
            top: 400,
            bottom: 500,
            width: 100,
            height: 100,
            centerX: 450,
            centerY: 450
        }
    ]);
    for (const invalidPadding of [null, '', false, true]) {
        assert.deepEqual(
            JSON.parse(JSON.stringify(manager.getModelInputRegionRects({ padding: invalidPadding }))),
            [
                {
                    left: 392,
                    right: 508,
                    top: 392,
                    bottom: 508,
                    width: 116,
                    height: 116,
                    centerX: 450,
                    centerY: 450
                }
            ]
        );
    }
    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects({ padding: '12' }))), [
        {
            left: 388,
            right: 512,
            top: 388,
            bottom: 512,
            width: 124,
            height: 124,
            centerX: 450,
            centerY: 450
        }
    ]);
});

test('core model input regions keep per-drawable mapped geometry when direct vertices are unavailable', () => {
    const harness = createCoreHarness({ innerWidth: 800, innerHeight: 600 });
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    manager.currentModel = {
        internalModel: {
            coreModel: {
                getDrawableCount: () => 2
            }
        }
    };
    manager.pixi_app = {
        renderer: {
            screen: { width: 800, height: 600 }
        }
    };
    manager.getModelScreenBounds = () => ({
        left: 100,
        right: 500,
        top: 60,
        bottom: 560,
        width: 400,
        height: 500
    });
    manager._getModelLogicalRect = () => ({
        left: -1,
        right: 1,
        top: -1,
        bottom: 1,
        width: 2,
        height: 2
    });
    manager._ensureModelWorldTransform = () => {};
    manager._isDrawableRenderable = () => true;
    manager._getDrawableDirectScreenRect = () => null;
    manager._getDrawableScreenRect = (index) => index === 0
        ? {
            left: 140,
            right: 240,
            top: 120,
            bottom: 260,
            width: 100,
            height: 140
        }
        : {
            left: 300,
            right: 420,
            top: 280,
            bottom: 500,
            width: 120,
            height: 220
        };

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects({ padding: 0 }))), [
        {
            left: 140,
            right: 240,
            top: 120,
            bottom: 260,
            width: 100,
            height: 140,
            centerX: 190,
            centerY: 190
        },
        {
            left: 300,
            right: 420,
            top: 280,
            bottom: 500,
            width: 120,
            height: 220,
            centerX: 360,
            centerY: 390
        }
    ]);
});

test('core model input regions enumerate visible legacy Cubism 2 draw data', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    const drawContexts = [
        { _$IP: 0, _$VS: 1, baseOpacity: 1, _$yo: () => true },
        { _$IP: 1, _$VS: 1, baseOpacity: 1, _$yo: () => true },
        { _$IP: 2, _$VS: 1, baseOpacity: 1, _$yo: () => true },
        { _$IP: 3, _$VS: 1, baseOpacity: 1, _$yo: () => false },
        { _$IP: 4, _$VS: 1, baseOpacity: 1, _$yo: () => true }
    ];
    const drawData = [
        { getOpacity: () => 1 },
        { getOpacity: () => 0 },
        { getOpacity: () => 1 },
        { getOpacity: () => 1 }
    ];
    const modelContext = {
        _$8b: drawContexts,
        _$Hr: [
            { getPartsOpacity: () => 1 },
            { getPartsOpacity: () => 1 },
            { getPartsOpacity: () => 0 },
            { getPartsOpacity: () => 1 }
        ],
        getDrawData: (index) => drawData[index]
    };
    manager.currentModel = {
        internalModel: {
            coreModel: {
                getModelContext: () => modelContext
            },
            drawDataCount: 5,
            getDrawableBounds: (index) => index === 0
                ? { x: -1, y: -2, width: 1, height: 2 }
                : { x: 0, y: 0, width: 2, height: 3 }
        }
    };
    manager.getModelScreenBounds = () => ({ left: 0, right: 100, top: 0, bottom: 100 });
    manager._ensureModelWorldTransform = () => {};
    manager._getDrawableScreenRect = (index) => ({
        left: index * 10,
        right: index * 10 + 5,
        top: 0,
        bottom: 5,
        width: 5,
        height: 5
    });

    assert.deepEqual(
        JSON.parse(JSON.stringify(manager._getModelLogicalRect())),
        { x: -1, y: -2, width: 3, height: 5 }
    );
    assert.deepEqual(
        JSON.parse(JSON.stringify(manager._getRenderableDrawableScreenRects(null, null, true))),
        [
            {
                index: 0,
                rect: { left: 0, right: 5, top: 0, bottom: 5, width: 5, height: 5 }
            }
        ]
    );
});

test('core drawable collection keeps direct vertices when model mapping bounds are unavailable', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    manager.currentModel = {
        internalModel: {
            coreModel: {
                getDrawableCount: () => 1
            }
        }
    };
    manager.getModelScreenBounds = () => null;
    manager._getModelLogicalRect = () => null;
    manager._ensureModelWorldTransform = () => {};
    manager._isDrawableRenderable = () => true;
    manager._getDrawableDirectScreenRect = () => ({
        left: 20,
        right: 80,
        top: 30,
        bottom: 90,
        width: 60,
        height: 60,
        centerX: 50,
        centerY: 60
    });

    assert.deepEqual(
        JSON.parse(JSON.stringify(manager._getRenderableDrawableScreenRects(null, null, false))),
        [
            {
                left: 20,
                right: 80,
                top: 30,
                bottom: 90,
                width: 60,
                height: 60,
                centerX: 50,
                centerY: 60
            }
        ]
    );
});

test('core DisplayInfo collection uses legacy Cubism 2 drawable count fallback', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    manager.currentModel = {
        internalModel: {
            coreModel: {},
            drawDataCount: 1
        }
    };
    manager.getModelScreenBounds = () => ({
        left: 0,
        right: 100,
        top: 0,
        bottom: 100,
        width: 100,
        height: 100
    });
    manager._getModelLogicalRect = () => ({ x: -1, y: -1, width: 2, height: 2 });
    manager._getCoreModelPartIds = () => ['PartFace'];
    manager._getCoreModelDrawableParentPartIndices = () => [0];
    manager._getCoreModelPartParentPartIndices = () => [-1];
    manager._partIndexMatchesTargetIds = () => true;
    manager._isDrawableRenderable = () => true;
    manager._getDrawableScreenRect = () => ({
        left: 20,
        right: 80,
        top: 10,
        bottom: 70,
        width: 60,
        height: 60,
        centerX: 50,
        centerY: 40
    });

    assert.deepEqual(
        JSON.parse(JSON.stringify(manager._collectDisplayInfoPartScreenRectInfo(['PartFace'], 'face'))),
        {
            rect: {
                left: 20,
                right: 80,
                top: 10,
                bottom: 70,
                width: 60,
                height: 60,
                centerX: 50,
                centerY: 40
            },
            mode: 'face',
            source: 'displayInfo'
        }
    );
});

test('core drawable fallback transforms logical corners through a rotated model', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    manager.currentModel = {
        internalModel: {
            localTransform: { a: 1, b: 0, c: 0, d: 1, tx: 0, ty: 0 },
            getDrawableBounds: () => ({ x: 10, y: 20, width: 30, height: 40 })
        },
        worldTransform: { a: 0, b: 1, c: -1, d: 0, tx: 300, ty: 100 }
    };
    manager._getDrawableVertexSequence = () => null;

    assert.deepEqual(JSON.parse(JSON.stringify(manager._getDrawableScreenRect(
        0,
        { x: 0, y: 0, width: 100, height: 100 },
        { left: 0, right: 500, top: 0, bottom: 500, width: 500, height: 500 },
        true
    ))), {
        left: 240,
        right: 280,
        top: 110,
        bottom: 140,
        width: 40,
        height: 30,
        centerX: 260,
        centerY: 125
    });
});

test('core edge peek fallback maps drawables against unclipped model bounds before viewport clipping', () => {
    const harness = createCoreHarness({ innerWidth: 800, innerHeight: 600 });
    const manager = new harness.Live2DManager();
    manager._isModelReadyForInteraction = true;
    const model = {
        destroyed: false,
        getBounds: () => ({
            left: -390,
            right: 110,
            top: 0,
            bottom: 600,
            width: 500,
            height: 600
        }),
        internalModel: {
            coreModel: {
                getDrawableCount: () => 1
            }
        }
    };
    manager.currentModel = model;
    manager._live2DPeekState = { active: true, model };
    manager.pixi_app = {
        renderer: {
            screen: { width: 800, height: 600 }
        }
    };
    manager._getModelLogicalRect = () => ({
        x: -1,
        y: -1,
        width: 2,
        height: 2
    });
    manager._getDrawableLogicalRect = () => ({
        x: 0.6,
        y: -0.5,
        width: 0.4,
        height: 1
    });
    manager._getDrawableDirectScreenRect = () => null;
    manager._ensureModelWorldTransform = () => {};
    manager._isDrawableRenderable = () => true;

    assert.deepEqual(JSON.parse(JSON.stringify(manager.getModelInputRegionRects({ padding: 0 }))), [
        {
            left: 10,
            right: 110,
            top: 150,
            bottom: 450,
            width: 100,
            height: 300,
            centerX: 60,
            centerY: 300
        }
    ]);
});

test('ordinary browser runtime cannot arm edge peek', async () => {
    const harness = createHarness({ desktopRuntime: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });

    assert.equal(await manager._tryApplyLive2DPeek(model), false);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(model.x, 0);
    assert.equal(model.interactive, true);
});

test('idle anchored model becomes fully hidden and non-interactive', async () => {
    const harness = createHarness({ interactionActive: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    assert.equal(manager._live2DPeekState.phase, 'hiding');
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.ok(model.getBounds().right < 0);
    assert.equal(model.interactive, false);
    assert.equal(manager._live2DPeekState.visibleBounds.left, 0);
});

test('peek reveal uses a soft overshoot and settles on the exact anchor', async () => {
    const harness = createHarness({ interactionActive: true });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    const targetX = manager._live2DPeekState.peekX;
    flushNextFrame(harness, 225);
    assert.ok(model.x < targetX, 'soft-back easing should briefly pass the left anchor');
    flushNextFrame(harness, 400);
    assert.equal(await enterPromise, true);
    assert.equal(model.x, targetX);
    assert.equal(manager._live2DPeekState.phase, 'peeking');
});

test('reduced-motion preference completes the peek transition without RAF', async () => {
    const harness = createHarness({
        interactionActive: false,
        reducedMotion: true
    });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });

    assert.equal(await manager._tryApplyLive2DPeek(model), true);
    assert.equal(harness.rafQueue.length, 0);
    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.equal(model.interactive, false);
});

test('parent Edge Peek stays visible until the Stealth Mode child is enabled', async () => {
    const harness = createHarness({
        interactionActive: false,
        stealthModeEnabled: false
    });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    harness.window.live2dManager = manager;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(manager._live2DPeekState.phase, 'peeking');
    assert.equal(model.interactive, true);
    assert.ok(model.getBounds().right > 0);

    harness.setStealthModeEnabled(true);
    harness.window.dispatchEvent({
        type: 'neko:widget-mode-state-changed',
        detail: { enabled: true, stealthEnabled: true }
    });
    assert.equal(manager._live2DPeekState.phase, 'hiding');
    flushNextFrame(harness);
    await Promise.resolve();
    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.equal(model.interactive, false);
});

test('interaction state reveals and then hides the existing anchor', async () => {
    const harness = createHarness({ interactionActive: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    harness.window.live2dManager = manager;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);

    harness.window.dispatchEvent({
        type: 'neko:widget-interaction-state-changed',
        detail: { active: true, reason: 'user-message' }
    });
    assert.equal(manager._live2DPeekState.phase, 'revealing');
    flushNextFrame(harness);
    await Promise.resolve();
    assert.equal(manager._live2DPeekState.phase, 'peeking');
    assert.equal(model.interactive, true);
    assert.ok(model.getBounds().right > 0);

    harness.window.dispatchEvent({
        type: 'neko:widget-interaction-state-changed',
        detail: { active: false, reason: 'complete' }
    });
    assert.equal(manager._live2DPeekState.phase, 'hiding');
    flushNextFrame(harness);
    await Promise.resolve();
    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.equal(model.interactive, false);
    assert.ok(model.getBounds().right < 0);
});

test('new interaction transition cancels stale animation writeback', async () => {
    const harness = createHarness({ interactionActive: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    harness.window.live2dManager = manager;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    await enterPromise;

    harness.window.dispatchEvent({
        type: 'neko:widget-interaction-state-changed',
        detail: { active: true, reason: 'start' }
    });
    harness.window.dispatchEvent({
        type: 'neko:widget-interaction-state-changed',
        detail: { active: false, reason: 'cancel' }
    });
    assert.equal(manager._live2DPeekState.phase, 'hiding');

    flushNextFrame(harness);
    flushNextFrame(harness);
    await Promise.resolve();
    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.equal(model.interactive, false);
    assert.ok(model.getBounds().right < 0);
});

test('display change rebuilds the active anchor against the refreshed display', async () => {
    const currentDisplay = {
        screenX: 0,
        screenY: 0,
        width: 1000,
        height: 800,
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({
        interactionActive: false,
        currentDisplay
    });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    harness.window.live2dManager = manager;
    manager.currentModel = model;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    await waitForQueuedFrame(harness);
    flushNextFrame(harness);
    await enterPromise;
    const hiddenRotation = model.rotation;
    const hiddenScaleX = model.scale.x;
    currentDisplay.height = 1000;
    currentDisplay.workArea.height = 1000;
    harness.window.innerHeight = 1000;
    harness.window.screen.height = 1000;
    harness.window.dispatchEvent({ type: 'electron-display-changed' });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(
        manager.isLive2DPeekActive(),
        false,
        'anchor restore must wait until the renderer delayed resize has settled'
    );
    harness.window.dispatchEvent({ type: 'electron-display-changed' });
    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setTimeout(resolve, 180));
    flushNextFrame(harness);
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(manager.isLive2DPeekActive(), true);
    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.equal(model.x, -502);
    assert.equal(model.y, 225);
    assert.equal(model.rotation, hiddenRotation);
    assert.equal(model.scale.x, hiddenScaleX);
    assert.equal(model.interactive, false);
});

test('display change preserves a precise side head ratio and pose', async () => {
    const currentDisplay = {
        id: 'display-test',
        screenX: 0,
        screenY: 0,
        bounds: { x: 0, y: 0, width: 1000, height: 800 },
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay, reducedMotion: true });
    const manager = new harness.Live2DManager();
    const ratio = 0.65;
    const model = createRotatingModel({ x: 0, y: ratio * 800 - 110 });
    manager.currentModel = model;
    manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
    manager.getHeadDetectionGeometryInfo = () => {
        const anchor = model.transformPoint(150, 110);
        return { reliableHeadRect: true, headAnchor: anchor, rawHeadAnchor: anchor };
    };
    manager.getBodyScreenRectInfo = () => {
        const waist = model.transformPoint(150, 330);
        return { rect: { centerX: waist.x, bottom: waist.y } };
    };
    harness.window.live2dManager = manager;

    assert.equal(await manager._tryApplyLive2DPeek(model, {
        edge: 'left',
        side: 'left',
        verticalEdge: '',
        geometry: model.getBounds(),
        workArea: { left: 0, top: 0, right: 1000, bottom: 800, width: 1000, height: 800 }
    }), true);
    const originalRotation = manager._live2DPeekState.peekRotation;

    currentDisplay.bounds.height = 1000;
    currentDisplay.workArea.height = 1000;
    harness.window.innerHeight = 1000;
    harness.window.screen.height = 1000;
    harness.window.dispatchEvent({ type: 'electron-display-changed' });
    await new Promise((resolve) => setImmediate(resolve));
    harness.window.dispatchEvent({ type: 'electron-display-changed' });
    await new Promise((resolve) => setTimeout(resolve, 180));
    await new Promise((resolve) => setImmediate(resolve));

    assert.equal(manager.isLive2DPeekActive(), true);
    assertClose(manager._live2DPeekState.headAnchorRatio, ratio, 'display-restored head ratio');
    assertClose(manager._live2DPeekState.peekRotation, originalRotation, 'display-restored pose');
    assertClose(manager.getHeadScreenAnchor().y, ratio * 1000, 'display-restored head y', 0.001);
});

test('non-display clear invalidates a pending display anchor restore', async () => {
    const currentDisplay = {
        screenX: 0,
        screenY: 0,
        width: 1000,
        height: 800,
        workArea: { x: 0, y: 0, width: 1000, height: 800 }
    };
    const harness = createHarness({ currentDisplay });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    harness.window.live2dManager = manager;
    manager.currentModel = model;

    const enterPromise = manager._tryApplyLive2DPeek(model);
    await waitForQueuedFrame(harness);
    flushNextFrame(harness);
    await enterPromise;

    harness.window.dispatchEvent({ type: 'electron-display-changed' });
    await new Promise((resolve) => setImmediate(resolve));
    harness.window.nekoLive2DPeek.clear('model-reload');
    await new Promise((resolve) => setTimeout(resolve, 180));

    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(harness.rafQueue.length, 0);
    assert.equal(model.x, 0);
    assert.equal(model.y, 120);
});

test('core model bounds are null while an anchor is hiding or hidden', () => {
    const harness = createCoreHarness();
    const manager = new harness.Live2DManager();
    const model = createModel({ x: -502 });
    manager.currentModel = model;
    manager._live2DPeekState = { active: true, phase: 'hidden', model };

    assert.equal(manager.getModelScreenBounds(), null);
    manager._live2DPeekState.phase = 'hiding';
    assert.equal(manager.getModelScreenBounds(), null);
});

// Edge-peek lock contract tests. These exercise the Live2D-specific effective lock
// boundary without changing the ordinary manager.isLocked state.
test('ordinary lock followed by edge lock restores the original canvas style in either unlock order', () => {
    for (const edgeFirst of [false, true]) {
        const canvas = { style: createInlineStyle({ 'pointer-events': 'auto', cursor: 'grab' }) };
        const elements = { 'live2d-canvas': canvas };
        const harness = createHarness({ controls: elements });
        const core = createCoreHarness({ elementsById: elements });
        const manager = new harness.Live2DManager();
        manager.setLocked = core.Live2DManager.prototype.setLocked;
        manager.setLocked(true);
        harness.window.edgePeekLockEnabled = true;
        manager._live2DPeekState = { active: true, phase: 'peeking' };
        manager.syncLive2DEffectiveInputLock();
        if (edgeFirst) {
            manager.clearLive2DPeek();
            assert.equal(canvas.style.pointerEvents, 'none');
            manager.setLocked(false);
        } else {
            manager.setLocked(false);
            assert.equal(canvas.style.pointerEvents, 'none');
            manager.clearLive2DPeek();
        }
        assert.equal(canvas.style.pointerEvents, 'auto');
        assert.equal(canvas.style.cursor, 'grab');
    }
});

test('locked reveal stays non-interactive until the animation settles', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel();
    manager.currentModel = model;
    harness.window.edgePeekLockEnabled = true;
    manager._live2DPeekState = {
        active: true, model, phase: 'hidden', baseInteractive: true,
        peekX: 20, peekY: 30, peekRotation: 0, peekScaleX: 1,
    };
    const work = manager._setLive2DPeekVisibility(true);
    assert.equal(manager._live2DPeekState.phase, 'revealing');
    assert.equal(model.interactive, false);
    flushNextFrame(harness);
    await work;
    assert.equal(manager._live2DPeekState.phase, 'peeking');
    assert.equal(manager.isLive2DEffectiveLocked(), true);
});

test('toggling edge lock during reveal updates interaction without changing the peeking-only lock contract', async () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    const model = createModel();
    manager.currentModel = model;
    manager._live2DPeekState = {
        active: true, model, phase: 'hidden', baseInteractive: true,
        peekX: 20, peekY: 30, peekRotation: 0, peekScaleX: 1,
    };
    const work = manager._setLive2DPeekVisibility(true);
    assert.equal(model.interactive, true);
    for (const enabled of [true, false, true]) {
        harness.window.edgePeekLockEnabled = enabled;
        harness.window.dispatchEvent({ type: 'neko-edge-peek-lock-changed' });
        assert.equal(model.interactive, !enabled);
        assert.equal(manager.isLive2DEffectiveLocked(), false);
    }
    flushNextFrame(harness);
    await work;
    assert.equal(manager._live2DPeekState.phase, 'peeking');
    assert.equal(manager.isLive2DEffectiveLocked(), true);
});

test('effective Live2D lock follows ordinary lock or peeking edge-lock matrix', () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    manager.isLocked = false;
    const phases = ['unanchored', 'revealing', 'peeking', 'hiding', 'hidden'];
    for (const phase of phases) {
        manager._live2DPeekState = { active: true, phase };
        harness.window.edgePeekLockEnabled = true;
        assert.equal(
            manager.isLive2DEffectiveLocked(),
            phase === 'peeking',
            `edge lock phase ${phase}`
        );
    }
    manager._live2DPeekState = { active: true, phase: 'peeking' };
    harness.window.edgePeekLockEnabled = false;
    assert.equal(manager.isLive2DEffectiveLocked(), false);
    manager.isLocked = true;
    assert.equal(manager.isLive2DEffectiveLocked(), true);
});

test('effective Live2D lock requires an active peeking state', () => {
    const harness = createHarness();
    const manager = new harness.Live2DManager();
    manager.isLocked = false;
    harness.window.edgePeekLockEnabled = true;
    for (const state of [null, {}, { active: false, phase: 'peeking' }, { active: true, phase: 'hidden' }]) {
        manager._live2DPeekState = state;
        assert.equal(manager.isLive2DEffectiveLocked(), false);
    }
});

test('edge-peek input lock snapshots and restores canvas styles without changing ordinary lock', () => {
    const canvas = {
        style: createInlineStyle({ 'pointer-events': 'auto', cursor: 'grab' })
    };
    const harness = createHarness({ controls: { 'live2d-canvas': canvas } });
    const manager = new harness.Live2DManager();
    manager.isLocked = false;
    manager._live2DPeekState = { active: true, phase: 'peeking' };
    harness.window.edgePeekLockEnabled = true;

    manager.syncLive2DEffectiveInputLock();
    assert.equal(canvas.style.pointerEvents, 'none');
    assert.equal(canvas.style.cursor, 'default');
    assert.equal(manager.isLocked, false);

    harness.window.edgePeekLockEnabled = false;
    manager.syncLive2DEffectiveInputLock();
    assert.equal(canvas.style.pointerEvents, 'auto');
    assert.equal(canvas.style.cursor, 'grab');
    assert.equal(manager.isLocked, false);
});

test('edge-peek input lock does not restore over an ordinary lock', () => {
    const canvas = {
        style: createInlineStyle({ 'pointer-events': 'auto', cursor: 'grab' })
    };
    const harness = createHarness({ controls: { 'live2d-canvas': canvas } });
    const manager = new harness.Live2DManager();
    manager.isLocked = false;
    manager._live2DPeekState = { active: true, phase: 'peeking' };
    harness.window.edgePeekLockEnabled = true;
    manager.syncLive2DEffectiveInputLock();

    manager.isLocked = true;
    harness.window.edgePeekLockEnabled = false;
    manager.syncLive2DEffectiveInputLock();
    assert.equal(canvas.style.pointerEvents, 'none');
    assert.equal(canvas.style.cursor, 'default');
});

test('clearing a peeking state removes the locked hover fade class', () => {
    const containerClasses = new Set(['locked-hover-fade']);
    const container = { classList: { toggle: (name, enabled) => enabled ? containerClasses.add(name) : containerClasses.delete(name), contains: (name) => containerClasses.has(name) } };
    const harness = createHarness({ controls: { 'live2d-container': container } });
    const manager = new harness.Live2DManager();
    manager.isLocked = false;
    manager._live2DPeekState = { active: true, phase: 'peeking' };
    harness.window.edgePeekLockEnabled = true;

    manager._live2DPeekState = { active: false, phase: 'hidden' };
    manager.syncLive2DEffectiveInputLock();
    assert.equal(containerClasses.has('locked-hover-fade'), false);
});

function installPeekHostStage(harness, prepare, extra = {}) {
    const calls = [];
    harness.window.__nekoLive2DPeekHostStage = Object.assign({
        version: 1,
        prepare(detail) {
            calls.push(detail);
            return prepare(detail);
        }
    }, extra);
    return calls;
}

function createDeferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

async function flushMicrotasks(rounds = 6) {
    for (let i = 0; i < rounds; i += 1) await Promise.resolve();
}

test('host-staged peek parks the model off-screen until the host answers, then reveals', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const events = [];
    // 建立落点前会先清一次旧探身（active: false），这里只看新落点的事件。
    harness.window.addEventListener('neko:live2d-peek-changed', (event) => {
        if (event.detail && event.detail.active === true) events.push(event.detail);
    });
    const hostReady = createDeferred();
    const calls = installPeekHostStage(harness, () => hostReady.promise);

    const enterPromise = manager._tryApplyLive2DPeek(model);
    const state = manager._live2DPeekState;

    // 宿主接了：没有转身滑过去的动画，模型当场在屏外，等宿主挪窗口。
    assert.equal(calls.length, 1);
    assert.equal(harness.rafQueue.length, 0);
    assert.equal(state.phase, 'hidden');
    assert.equal(state.hostStagePending, true);
    assert.equal(model.x, state.hiddenX);
    assert.equal(model.y, state.hiddenY);
    assert.equal(model.rotation, state.peekRotation);
    assert.ok(model.getBounds().right < 0, 'model must be fully off-screen while the host moves its window');
    assert.equal(model.interactive, false);
    assert.equal(events.length, 1);
    assert.equal(events[0].phase, 'hidden');
    assert.equal(events[0].visible, false);
    assert.equal(events[0].reason, 'host-stage');

    const detail = calls[0];
    assert.equal(detail.side, 'left');
    assert.equal(detail.reveal, true);
    // 落点信息在宿主被问到的那一刻还没进入分段。
    assert.equal(detail.staged, false);
    assert.equal(detail.pending, false);
    const pendingInfo = manager.getLive2DPeekHostStageInfo();
    assert.equal(pendingInfo.staged, true);
    assert.equal(pendingInfo.pending, true);
    assert.equal(pendingInfo.phase, 'hidden');
    assert.equal(pendingInfo.revealOvershootPx, detail.revealOvershootPx);
    assert.equal(detail.visibleBounds.left, state.visibleBounds.left);
    assert.equal(detail.visibleBounds.right, state.visibleBounds.right);
    assert.equal(detail.visibleBounds.top, state.visibleBounds.top);
    assert.equal(detail.visibleBounds.bottom, state.visibleBounds.bottom);
    assert.ok(detail.revealOvershootPx > 0);

    await flushMicrotasks();
    assert.equal(harness.rafQueue.length, 0, 'reveal must not start before the host answers');

    hostReady.resolve(true);
    await waitForQueuedFrame(harness);
    assert.equal(state.hostStagePending, false);
    assert.equal(state.phase, 'revealing');
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(state.phase, 'peeking');
    assert.deepEqual(events.map((detail) => detail.reason), ['host-stage', 'anchor-created']);
    assert.equal(events[1].phase, 'peeking');
    assert.equal(model.x, state.peekX);
    assert.equal(model.interactive, true);
});

test('host-staged reveal never leaves the reported visible bounds plus overshoot', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const calls = installPeekHostStage(harness, () => Promise.resolve(true));

    const enterPromise = manager._tryApplyLive2DPeek(model);
    await waitForQueuedFrame(harness);
    const detail = calls[0];
    const limitRight = detail.visibleBounds.right + detail.revealOvershootPx;
    let maxRight = -Infinity;
    for (let time = 5; time <= 300; time += 5) {
        flushNextFrame(harness, time);
        const bounds = model.getBounds();
        maxRight = Math.max(maxRight, bounds.right);
        assert.ok(bounds.top >= detail.visibleBounds.top - 1e-6);
        assert.ok(bounds.bottom <= detail.visibleBounds.bottom + 1e-6);
        if (time < 300) await waitForQueuedFrame(harness);
    }
    assert.equal(await enterPromise, true);
    assert.ok(maxRight > detail.visibleBounds.right, 'the soft-back reveal should overshoot');
    assert.ok(maxRight <= limitRight, `overshoot ${maxRight} must stay within ${limitRight}`);
});

for (const side of ['left', 'right']) {
    test(`host-staged bottom-${side} peek reports the model over the taskbar`, async () => {
        const virtualBounds = { x: -1000, y: 0, width: 1000, height: 800 };
        const workArea = { ...virtualBounds, height: 720 };
        const harness = createHarness({
            innerWidth: 360,
            innerHeight: 340,
            platform: 'win32',
            currentDisplay: { bounds: virtualBounds, workArea },
            physicalCropState: { enabled: true, virtualBounds },
            interactionActive: true,
            reducedMotion: true
        });
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({
            x: side === 'left' ? 0 : virtualBounds.width,
            y: workArea.height - 182,
            height: 300,
            scaleX: side === 'left' ? 1 : -1
        });
        manager.getHeadScreenAnchor = () => model.transformPoint(150, 110);
        const calls = installPeekHostStage(harness, () => Promise.resolve(true));

        assert.equal(await manager._tryApplyLive2DPeek(model), true);
        assert.equal(calls.length, 1);
        assert.equal(calls[0].edge, `bottom-${side}`);
        const head = manager.getHeadScreenAnchor();
        assert.ok(head.y >= workArea.height - 64 && head.y <= workArea.height - 36);
        assert.ok(model.getBounds().bottom > virtualBounds.height);
        assert.equal(calls[0].visibleBounds.bottom, virtualBounds.height);
        assert.equal(manager.getLive2DPeekHostStageInfo().visibleBounds.bottom, virtualBounds.height);
    });

    test(`host-staged ${side} peek covers the slide across a side taskbar`, async () => {
        const bounds = { x: 0, y: 0, width: 1000, height: 800 };
        const isLeft = side === 'left';
        const workArea = { ...bounds, x: isLeft ? 160 : 0, width: 840 };
        const harness = createHarness({ currentDisplay: { bounds, workArea }, reducedMotion: true });
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({
            x: isLeft ? workArea.x : workArea.width,
            y: 280,
            width: 30,
            height: 60,
            scaleX: isLeft ? 1 : -1
        });
        const preparing = createDeferred();
        const hostReady = createDeferred();
        const calls = installPeekHostStage(harness, () => {
            preparing.resolve();
            return hostReady.promise;
        });
        const entering = manager._tryApplyLive2DPeek(model);
        await Promise.race([preparing.promise, entering]);
        assert.equal(calls.length, 1);
        const hidden = model.getBounds();
        assert.ok(isLeft ? hidden.right < 0 : hidden.left > bounds.width);
        hostReady.resolve(true);
        assert.equal(await entering, true);
        assert.equal(calls[0].edge, side);
        const settled = model.getBounds();
        assert.ok(isLeft ? settled.left > 0 : settled.right < bounds.width);
        const reported = calls[0].visibleBounds;
        assert.equal(isLeft ? reported.left : reported.right, isLeft ? 0 : bounds.width);
    });
}

test('host-staged peek stays hidden in stealth mode without an interaction', async () => {
    const harness = createHarness({ interactionActive: false, stealthModeEnabled: true });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const events = [];
    harness.window.addEventListener('neko:live2d-peek-changed', (event) => {
        if (event.detail && event.detail.active === true) events.push(event.detail);
    });
    const calls = installPeekHostStage(harness, () => Promise.resolve(true));

    const enterPromise = manager._tryApplyLive2DPeek(model);
    assert.equal(calls[0].reveal, false);
    assert.equal(await enterPromise, true);
    // 和不分段时一样，落定后发一次 anchor-created（首次探身提示只认这个）。
    assert.deepEqual(events.map((detail) => detail.reason), ['host-stage', 'anchor-created']);
    assert.equal(events[1].phase, 'hidden');
    assert.equal(events[1].visible, false);
    assert.equal(harness.rafQueue.length, 0);
    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.equal(manager._live2DPeekState.hostStagePending, false);
    assert.ok(model.getBounds().right < 0);
    assert.equal(model.interactive, false);
});

test('visibility requests during the host stage wait for the host answer', async () => {
    const harness = createHarness({ interactionActive: false, stealthModeEnabled: true });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    harness.window.live2dManager = manager;
    const hostReady = createDeferred();
    installPeekHostStage(harness, () => hostReady.promise);

    const enterPromise = manager._tryApplyLive2DPeek(model);
    harness.window.NekoWidgetInteraction.isActive = () => true;
    harness.window.dispatchEvent({
        type: 'neko:widget-interaction-state-changed',
        detail: { active: true, reason: 'user-message' }
    });
    await flushMicrotasks();
    assert.equal(manager._live2DPeekState.phase, 'hidden');
    assert.equal(harness.rafQueue.length, 0, 'the reveal would land in the stale host window');

    hostReady.resolve(true);
    await waitForQueuedFrame(harness);
    // 回话那一刻互动还在：按当时的状态探出。
    assert.equal(manager._live2DPeekState.phase, 'revealing');
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(manager._live2DPeekState.phase, 'peeking');
});

test('host stage times out and reveals when the host never answers', async () => {
    const pendingTimers = [];
    const timers = {
        setTimeout(callback, delay) {
            const timer = { callback, delay, cleared: false };
            pendingTimers.push(timer);
            return timer;
        },
        clearTimeout(timer) {
            if (timer) timer.cleared = true;
        }
    };
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false, timers });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    installPeekHostStage(harness, () => new Promise(() => {}));

    const enterPromise = manager._tryApplyLive2DPeek(model);
    await flushMicrotasks();
    assert.equal(harness.rafQueue.length, 0);
    const stageTimers = pendingTimers.filter((timer) => !timer.cleared);
    assert.equal(stageTimers.length, 1);
    assert.equal(stageTimers[0].delay, 600);

    stageTimers[0].callback();
    await waitForQueuedFrame(harness);
    assert.equal(manager._live2DPeekState.phase, 'revealing');
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(manager._live2DPeekState.phase, 'peeking');
    assert.equal(model.x, manager._live2DPeekState.peekX);
});

test('a rejected host stage still reveals the model', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    installPeekHostStage(harness, () => Promise.reject(new Error('host failed')));

    const enterPromise = manager._tryApplyLive2DPeek(model);
    await waitForQueuedFrame(harness);
    assert.equal(manager._live2DPeekState.phase, 'revealing');
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    assert.equal(manager._live2DPeekState.phase, 'peeking');
});

test('clearing the peek during the host stage restores the base pose and skips the reveal', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const hostReady = createDeferred();
    installPeekHostStage(harness, () => hostReady.promise);

    const enterPromise = manager._tryApplyLive2DPeek(model);
    assert.ok(model.getBounds().right < 0);
    manager.clearLive2DPeek('widget-mode-disabled');
    assert.equal(model.x, 0);
    assert.equal(model.rotation, 0);
    assert.equal(model.interactive, true);

    hostReady.resolve(true);
    assert.equal(await enterPromise, false);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(harness.rafQueue.length, 0);
    assert.equal(model.x, 0);
});

test('hosts that do not take the stage keep the ordinary peek animation', async () => {
    const variants = [
        // 没声明能力。
        (harness) => {
            harness.window.__nekoLive2DPeekHostStage = { prepare: () => Promise.resolve(true) };
        },
        // 声明了但这次不接（比如省算力没开）。
        (harness) => installPeekHostStage(harness, () => false),
        (harness) => installPeekHostStage(harness, () => undefined),
        // 宿主抛错。
        (harness) => installPeekHostStage(harness, () => {
            throw new Error('host failed');
        })
    ];
    for (const install of variants) {
        const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
        const manager = new harness.Live2DManager();
        const model = createModel({ x: 0 });
        install(harness);

        const enterPromise = manager._tryApplyLive2DPeek(model);
        // 和没有宿主时一样：同步进入 revealing，模型还在原位，从原位播动画过去。
        assert.equal(manager._live2DPeekState.phase, 'revealing');
        assert.equal(manager._live2DPeekState.hostStagePending, undefined);
        assert.equal(model.x, 0);
        assert.equal(model.rotation, 0);
        assert.equal(harness.rafQueue.length, 1);
        flushNextFrame(harness);
        assert.equal(await enterPromise, true);
        assert.equal(manager._live2DPeekState.phase, 'peeking');
    }
});

test('a host stage superseded by a newer anchor does not drive the newer anchor', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const firstReady = createDeferred();
    let callCount = 0;
    // 第一次接，第二次不接（走原来的动画）。
    installPeekHostStage(harness, () => {
        callCount += 1;
        return callCount === 1 ? firstReady.promise : false;
    });

    const firstPromise = manager._tryApplyLive2DPeek(model);
    const firstState = manager._live2DPeekState;
    assert.equal(firstState.hostStagePending, true);

    manager.clearLive2DPeek('widget-mode-anchor-prepare');
    const secondPromise = manager._tryApplyLive2DPeek(model);
    const secondState = manager._live2DPeekState;
    assert.notEqual(secondState, firstState);
    assert.equal(secondState.phase, 'revealing');

    firstReady.resolve(true);
    assert.equal(await firstPromise, false, 'the superseded stage must not report the newer anchor as its own');
    assert.equal(secondState.phase, 'revealing');
    flushNextFrame(harness);
    assert.equal(await secondPromise, true);
    assert.equal(secondState.phase, 'peeking');
});

test('peek host stage info describes the anchor and is null without one', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });

    assert.equal(manager.getLive2DPeekHostStageInfo(), null);

    const enterPromise = manager._tryApplyLive2DPeek(model);
    flushNextFrame(harness);
    assert.equal(await enterPromise, true);
    const state = manager._live2DPeekState;
    const info = manager.getLive2DPeekHostStageInfo();
    assert.equal(info.phase, 'peeking');
    assert.equal(info.side, 'left');
    assert.equal(info.staged, false);
    assert.equal(info.pending, false);
    assert.equal(info.visibleBounds.left, state.visibleBounds.left);
    assert.equal(info.visibleBounds.right, state.visibleBounds.right);
    assert.equal(info.visibleBounds.top, state.visibleBounds.top);
    assert.equal(info.visibleBounds.bottom, state.visibleBounds.bottom);
    assert.equal(
        info.revealOvershootPx,
        Math.ceil(Math.abs(state.peekX - state.hiddenX) * 0.031)
    );
    // 返回的是副本，宿主改它不影响探身状态。
    info.visibleBounds.left = -999;
    assert.notEqual(state.visibleBounds.left, -999);

    manager.clearLive2DPeek('manual');
    assert.equal(manager.getLive2DPeekHostStageInfo(), null);
});

test('a peek cleared from inside the host prepare call is not written back to the hidden pose', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    // 宿主在 prepare 里同步清掉了探身（比如它顺手派发了关掉贴边探身的事件），然后仍然返回 Promise。
    installPeekHostStage(harness, () => {
        manager.clearLive2DPeek('widget-mode-disabled');
        return Promise.resolve(true);
    });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    assert.equal(manager.isLive2DPeekActive(), false);
    assert.equal(model.x, 0, 'the cleared anchor must not be parked off-screen');
    assert.equal(model.rotation, 0);
    assert.equal(model.interactive, true);
    assert.equal(await enterPromise, false);
    assert.equal(harness.rafQueue.length, 0);
    assert.equal(model.x, 0);
    assert.equal(model.interactive, true);
});

test('host-staged reveal of a rotated or mirrored model stays inside the reported bounds', async () => {
    const VIEW = { left: 0, top: 0, right: 1000, bottom: 800 };
    const onScreen = (bounds) => {
        const left = Math.max(bounds.left, VIEW.left);
        const right = Math.min(bounds.right, VIEW.right);
        const top = Math.max(bounds.top, VIEW.top);
        const bottom = Math.min(bounds.bottom, VIEW.bottom);
        return right > left && bottom > top ? { left, right, top, bottom } : null;
    };
    // 仿模型绕原点旋转；右侧的用镜像（scaleX: -1），模型占原点左边那一块。
    const cases = [
        { label: 'left side', x: 0, y: 100, scaleX: 1, edge: 'left' },
        { label: 'right side', x: 1000, y: 100, scaleX: -1, edge: 'right' },
        { label: 'top-left corner', x: 0, y: 0, scaleX: 1, edge: 'top-left' },
        { label: 'top-right corner', x: 1000, y: 0, scaleX: -1, edge: 'top-right' },
        { label: 'bottom-right corner', x: 1000, y: 560, scaleX: -1, edge: 'bottom-right' }
    ];
    for (const item of cases) {
        const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
        const manager = new harness.Live2DManager();
        const model = createRotatingModel({ x: item.x, y: item.y, scaleX: item.scaleX });
        const calls = installPeekHostStage(harness, () => Promise.resolve(true));

        const contact = harness.getLive2DPeekEdgeContact(manager, model);
        assert.equal(contact.edge, item.edge, item.label);
        assert.equal(harness.settleLive2DBaseAtEdgeContact(model, contact), true, item.label);
        const settled = harness.validateLive2DPeekEdgeContact(manager, model, contact);
        const enterPromise = manager._tryApplyLive2DPeek(model, settled);

        // 等宿主期间：转了角度、镜像之后的模型整个在屏外。
        const state = manager._live2DPeekState;
        assert.equal(state.hostStagePending, true, item.label);
        assert.notEqual(state.peekRotation, 0, `${item.label} is a rotated pose`);
        assert.equal(onScreen(model.getBounds()), null, `${item.label} must be fully off-screen while the host moves`);

        const detail = calls[0];
        const overshoot = detail.revealOvershootPx;
        const allowed = {
            left: detail.visibleBounds.left - (detail.side === 'right' ? overshoot : 0),
            right: detail.visibleBounds.right + (detail.side === 'left' ? overshoot : 0),
            top: detail.visibleBounds.top,
            bottom: detail.visibleBounds.bottom
        };
        await waitForQueuedFrame(harness);
        let sawModel = false;
        let leftAllowedOnce = false;
        for (let time = 5; time <= 300; time += 5) {
            flushNextFrame(harness, time);
            const visible = onScreen(model.getBounds());
            if (visible) {
                sawModel = true;
                const where = `${item.label} at ${time}ms`;
                assert.ok(visible.left >= allowed.left - 1e-6, `${where}: left ${visible.left} < ${allowed.left}`);
                assert.ok(visible.right <= allowed.right + 1e-6, `${where}: right ${visible.right} > ${allowed.right}`);
                assert.ok(visible.top >= allowed.top - 1e-6, `${where}: top ${visible.top} < ${allowed.top}`);
                assert.ok(visible.bottom <= allowed.bottom + 1e-6, `${where}: bottom ${visible.bottom} > ${allowed.bottom}`);
                if (visible.left < detail.visibleBounds.left - 1e-6 || visible.right > detail.visibleBounds.right + 1e-6) {
                    leftAllowedOnce = true;
                }
            }
            if (time < 300) await waitForQueuedFrame(harness);
        }
        assert.equal(await enterPromise, true, item.label);
        assert.equal(sawModel, true, item.label);
        assert.equal(leftAllowedOnce, true, `${item.label}: the soft-back reveal should use the overshoot allowance`);
        // 停稳后露在屏内的部分就是报给宿主的那一块。
        const final = onScreen(model.getBounds());
        assertClose(final.left, detail.visibleBounds.left, `${item.label} final left`);
        assertClose(final.right, detail.visibleBounds.right, `${item.label} final right`);
        assertClose(final.top, detail.visibleBounds.top, `${item.label} final top`);
        assertClose(final.bottom, detail.visibleBounds.bottom, `${item.label} final bottom`);
    }
});

test('a host promise that rejects after the peek was cleared inside prepare is not left unhandled', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const unhandled = [];
    const onUnhandled = (reason) => unhandled.push(reason);
    process.on('unhandledRejection', onUnhandled);
    try {
        installPeekHostStage(harness, () => {
            manager.clearLive2DPeek('widget-mode-disabled');
            return Promise.reject(new Error('host failed after cancel'));
        });
        assert.equal(await manager._tryApplyLive2DPeek(model), false);
        // unhandledRejection 在微任务清空之后的那一轮才派发。
        await new Promise((resolve) => setImmediate(resolve));
        await new Promise((resolve) => setImmediate(resolve));
    } finally {
        process.removeListener('unhandledRejection', onUnhandled);
    }
    assert.deepEqual(unhandled, []);
    assert.equal(model.x, 0);
});

test('a visibility change started inside prepare owns the anchor: no parking and no stuck wait flag', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    // 宿主在 prepare 里同步触发了一次探出（比如它顺手派发了互动事件），然后仍然返回 Promise。
    installPeekHostStage(harness, () => {
        void manager._setLive2DPeekVisibility(true, 'interaction-state');
        return Promise.resolve(true);
    });

    const enterPromise = manager._tryApplyLive2DPeek(model);
    const state = manager._live2DPeekState;
    assert.equal(state.phase, 'revealing', 'the in-flight reveal keeps the anchor');
    assert.equal(model.x, 0, 'the model is not parked under a running animation');
    assert.notEqual(state.hostStagePending, true);
    assert.equal(await enterPromise, false);
    assert.notEqual(state.hostStagePending, true);

    flushNextFrame(harness);
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(state.phase, 'peeking');
    // 之后的探出、隐藏照常响应。
    void manager._setLive2DPeekVisibility(false, 'interaction-state');
    assert.equal(state.phase, 'hiding');
});

test('the wait flag is cleared even when the staged anchor lost its transition during the wait', async () => {
    const harness = createHarness({ interactionActive: true, stealthModeEnabled: false });
    const manager = new harness.Live2DManager();
    const model = createModel({ x: 0 });
    const hostReady = createDeferred();
    installPeekHostStage(harness, () => hostReady.promise);

    const enterPromise = manager._tryApplyLive2DPeek(model);
    const state = manager._live2DPeekState;
    assert.equal(state.hostStagePending, true);
    // 等待期间这个落点的转换被别处接手（转换号变了，落点对象还是同一个）。
    manager._live2DPeekTransitionId += 1;
    state.transitionId = manager._live2DPeekTransitionId;

    hostReady.resolve(true);
    assert.equal(await enterPromise, false);
    assert.equal(state.hostStagePending, false, 'a stuck flag would block every later reveal or hide');
    void manager._setLive2DPeekVisibility(true, 'interaction-state');
    assert.equal(state.phase, 'revealing');
});
