'use strict';

// Desktop default/reset position for the Live2D pet.
// Runs the real helper from live2d-core.js in a vm so the assertions check the
// returned coordinates, not just that the Niri helper is called.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const CORE_SOURCE = fs.readFileSync(
    path.join(PROJECT_ROOT, 'static/live2d/live2d-core.js'),
    'utf8'
);

function loadDefaultPosition() {
    const start = CORE_SOURCE.indexOf('window.nekoDesktopLive2dDefaultPosition = function');
    assert.notEqual(start, -1, 'helper not found in live2d-core.js');
    const end = CORE_SOURCE.indexOf('\n};', start);
    assert.notEqual(end, -1, 'helper end not found');
    const helperSource = CORE_SOURCE.slice(start, end + 3);

    const window = {
        innerWidth: 1200,
        innerHeight: 800,
        screen: { width: 1920, height: 1080 },
    };
    const context = vm.createContext({
        window,
        getLive2DNiriPetVirtualViewportSize: () => null,
        isLive2DReturnBallViewportSize: () => false,
    });
    vm.runInContext(helperSource, context);
    return { window, context };
}

function position(window, context, model, renderer) {
    return context.window.nekoDesktopLive2dDefaultPosition(model, renderer);
}

test('niri virtual viewport wins over the cropped physical window', () => {
    const { window, context } = loadDefaultPosition();
    context.getLive2DNiriPetVirtualViewportSize = () => ({ width: 1920, height: 1080 });

    const result = position(
        window,
        context,
        { width: 200, height: 300 },
        { screen: { width: 400, height: 600 } }
    );

    assert.equal(result.x, 1850);
    assert.equal(result.y, 1005);
});

test('without niri clipping, the visible window is the smaller viewport', () => {
    const { window, context } = loadDefaultPosition();

    const result = position(
        window,
        context,
        { width: 200, height: 300 },
        { screen: { width: 1920, height: 1080 } }
    );

    assert.equal(result.x, 1130);
    assert.equal(result.y, 725);
});

test('a missing renderer falls back to the window size', () => {
    const { window, context } = loadDefaultPosition();

    const result = position(window, context, { width: 200, height: 300 }, null);

    assert.equal(result.x, 1130);
    assert.equal(result.y, 725);
});

test('a return-ball window keeps the full renderer viewport', () => {
    const { window, context } = loadDefaultPosition();
    context.isLive2DReturnBallViewportSize = (w, h) => w <= 200 && h <= 200;
    window.innerWidth = 120;
    window.innerHeight = 120;

    const result = position(
        window,
        context,
        { width: 600, height: 900 },
        { screen: { width: 1920, height: 1080 } }
    );

    assert.equal(result.x, 1710);
    assert.equal(result.y, 855);
});

test('a fixed-size canvas keeps the model inside its own renderer', () => {
    const { window, context } = loadDefaultPosition();

    const result = position(
        window,
        context,
        { width: 100, height: 150 },
        { screen: { width: 200, height: 300 } }
    );

    assert.equal(result.x, 165);
    assert.equal(result.y, 262.5);
});
