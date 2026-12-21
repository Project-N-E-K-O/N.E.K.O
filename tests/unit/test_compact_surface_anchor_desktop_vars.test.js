'use strict';

// The compact chat bar's position is published as two sets of CSS variables: --compact-surface-* and,
// in the desktop chat window (chat.html), --desktop-compact-surface-*, which the stylesheet prefers.
// Things placed from them (the history handle on the bar's top edge, the choice layer ...) follow the
// bar only if both sets move together when the bar grows or shrinks.

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');

function fakeStyle() {
    const values = new Map();
    return {
        setProperty(name, value) { values.set(name, String(value)); },
        removeProperty(name) { values.delete(name); },
        getPropertyValue(name) { return values.get(name) || ''; },
    };
}

function loadHost({ electronChatWindow, layoutOverride = null }) {
    const shell = {
        style: fakeStyle(),
        attributes: new Map(),
        setAttribute(name, value) { this.attributes.set(name, String(value)); },
        removeAttribute(name) { this.attributes.delete(name); },
    };
    const root = { style: fakeStyle() };
    const metrics = { width: 408, height: 62 };
    // What this file gives the functions under test (syncCompactSurfaceAnchor, getCompactSurfaceTarget).
    // The script defines some of these itself (getShell ...), so they are put back after it has loaded.
    const stubs = {
        getShell: () => shell,
        isCompactHomeMinimizeBallEnabled: () => true,
        isElectronChatWindow: () => electronChatWindow,
        getElectronCompactLayoutOverride: () => layoutOverride,
        getCompactSurfaceMetrics: () => metrics,
        isCompactOnlyElectronRuntimeChatHost: () => false,
        loadCompactSurfacePosition: () => null,
        getCompactMinimizeBallAvatarBounds: () => null,
        isMobileWidth: () => false,
        // What the anchor sync announces afterwards is covered elsewhere; here only the variables matter.
        dispatchCompactSurfaceLayoutChange: () => {},
        syncCompactInteractionGeometry: () => {},
        COMPACT_SURFACE_VIEWPORT_PAD_TOP: 8,
        COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM: 14,
        COMPACT_SURFACE_VIEWPORT_PAD_X: 8,
        COMPACT_SURFACE_ELECTRON_DEFAULT_BOTTOM_GAP: 14,
        COMPACT_SURFACE_DEFAULT_HEIGHT: 58,
        COMPACT_SURFACE_SINGLE_LINE_HEIGHT: 58,
        COMPACT_SURFACE_AVATAR_VERTICAL_RATIO: 0.72,
        compactSurfaceAnchorSnapshot: '',
        compactSurfaceAnchorLocked: false,
    };
    const windowObj = {
        innerWidth: 440,
        innerHeight: 600,
        dispatchEvent() {},
        reactChatWindowHost: {},
    };
    const sandbox = {
        window: windowObj,
        document: { documentElement: root, querySelector: () => null, querySelectorAll: () => [] },
        CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
        Number, Math, JSON, Array, Object, Date,
    };
    const relPath = 'static/app/app-react-chat-window/geometry-and-messages.js';
    const { chatHostContext, runMigratedPartInContext } = require(path.join(REPO_ROOT, 'static/app-part-test-utils.cjs'));
    const I = chatHostContext(sandbox, { ...stubs });
    runMigratedPartInContext(relPath, sandbox, { repoRoot: REPO_ROOT }).initGeometryAndMessages();
    const underTest = { syncCompactSurfaceAnchor: I.syncCompactSurfaceAnchor, getCompactSurfaceTarget: I.getCompactSurfaceTarget };
    Object.assign(I, stubs, underTest);
    return { I, shell, root, metrics };
}

const top = (target, name) => target.style.getPropertyValue(name);

test('in the desktop chat window without a shell layout, the desktop variables follow the bar as it grows', () => {
    const { I, shell, root, metrics } = loadHost({ electronChatWindow: true });

    I.syncCompactSurfaceAnchor();
    const oneRow = top(root, '--compact-surface-top');
    assert.equal(oneRow, `${600 - 62 - 14}px`);
    for (const target of [shell, root]) {
        assert.equal(top(target, '--desktop-compact-surface-top'), oneRow);
        assert.equal(top(target, '--desktop-compact-surface-height'), '62px');
    }

    // The draft wraps to five lines: the bar grows upwards, its bottom stays put.
    metrics.height = 150;
    I.syncCompactSurfaceAnchor();
    const grown = top(root, '--compact-surface-top');
    assert.equal(grown, `${600 - 150 - 14}px`);
    for (const target of [shell, root]) {
        assert.equal(top(target, '--desktop-compact-surface-top'), grown);
        assert.equal(top(target, '--desktop-compact-surface-height'), '150px');
        assert.equal(top(target, '--desktop-compact-surface-left'), top(target, '--compact-surface-left'));
        assert.equal(top(target, '--desktop-compact-surface-width'), top(target, '--compact-surface-width'));
    }
});

test('with the shell layout, both sets keep following the bar from the layout (unchanged)', () => {
    const layoutOverride = { surface: { left: 16, top: 520, width: 408, height: 62 }, workArea: { width: 1920, height: 1040 } };
    const { I, shell, root, metrics } = loadHost({ electronChatWindow: true, layoutOverride });

    metrics.height = 150;
    I.syncCompactSurfaceAnchor();
    for (const target of [shell, root]) {
        // Bottom of the shell's rect, minus the bar's own height.
        assert.equal(top(target, '--compact-surface-top'), `${520 + 62 - 150}px`);
        assert.equal(top(target, '--desktop-compact-surface-top'), `${520 + 62 - 150}px`);
    }
});

test('on the home page (not the desktop chat window) the desktop variables are not written', () => {
    const { I, shell, root, metrics } = loadHost({ electronChatWindow: false });

    metrics.height = 150;
    I.syncCompactSurfaceAnchor();
    assert.notEqual(top(root, '--compact-surface-top'), '');
    for (const target of [shell, root]) {
        assert.equal(top(target, '--desktop-compact-surface-top'), '');
        assert.equal(top(target, '--desktop-compact-surface-height'), '');
    }
});
