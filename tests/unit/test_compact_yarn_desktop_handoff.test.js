'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const { runMigratedPartInContext } = require(path.join(REPO_ROOT, 'static', 'app-part-test-utils.cjs'));

const MIGRATED_INIT_EXPORTS = {
    'static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js': 'initBootstrapShellStateMachine',
    'static/app/app-react-chat-window/bootstrap-03-launch-coordinator.js': 'initBootstrapLaunchCoordinator',
    'static/app/app-react-chat-window/geometry-and-messages.js': 'initGeometryAndMessages',
    'static/app/app-react-chat-window/message-bundle-actions-and-prompts.js': 'initMessageBundleActionsAndPrompts',
    'static/app/app-react-chat-window/minimize-and-idle-dock.js': 'initMinimizeAndIdleDock',
};

function loadClassicScript(relPath, sandbox) {
    const initExport = MIGRATED_INIT_EXPORTS[relPath];
    if (initExport) {
        const vmContext = vm.isContext(sandbox) ? sandbox : vm.createContext(sandbox);
        runMigratedPartInContext(relPath, vmContext, { repoRoot: REPO_ROOT })[initExport]();
        return;
    }
    const code = fs.readFileSync(path.join(REPO_ROOT, relPath), 'utf8');
    vm.runInNewContext(code, sandbox, { filename: relPath });
}

test('syncCompactInteractionGeometry skips emitting while yarn fold or handoff is active', () => {
    let activePhase = true;
    const dispatched = [];
    const windowObj = {
        innerWidth: 800,
        innerHeight: 600,
        dispatchEvent(ev) { dispatched.push(ev); },
        reactChatWindowHost: {},
        __appReactChatWindowParts: {
            isHomeCompactMinimizeBallRoute: () => true,
            getElectronCompactLayoutOverride: () => null,
            isCompactHomeMinimizeBallEnabled: () => true,
            getCurrentChatSurfaceMode: () => 'compact',
            getCurrentCompactChatState: () => 'capsule',
            isElectronCompactExternalBallEnabled: () => false,
            $: () => null,
            compactInteractionGeometrySnapshot: '',
        },
    };
    const sandbox = {
        window: windowObj,
        document: {
            querySelector(sel) {
                // Only active phase/handoff freezes geometry sync; static data-compact-yarn-rolling alone does not.
                if (sel.includes('data-compact-yarn-phase') || sel.includes('data-compact-yarn-handoff')) {
                    assert.ok(!sel.includes('data-compact-yarn-rolling'), 'static rolling style must not freeze geometry sync');
                    return activePhase ? { tagName: 'DIV' } : null;
                }
                return null;
            },
            querySelectorAll: () => [],
        },
        CustomEvent: function CustomEvent(type, init) {
            this.type = type;
            this.detail = init && init.detail;
        },
        Number,
        Math,
        JSON,
        Array,
        Object,
        Date,
    };

    loadClassicScript('static/app/app-react-chat-window/geometry-and-messages.js', sandbox);
    const I = windowObj.__appReactChatWindowParts;

    I.syncCompactInteractionGeometry();
    assert.equal(dispatched.length, 0, 'geometry event must be suppressed during active yarn fold');

    activePhase = false;
    I.syncCompactInteractionGeometry();
    assert.equal(dispatched.length, 1, 'geometry event resumes once yarn fold finishes');
    assert.equal(dispatched[0].type, 'neko:compact-interaction-geometry-change');
});

test('handleCompactMinimizeRequest delegates to desktop seamless handoff when available and falls back otherwise', () => {
    const modeCalls = [];
    let handoffCommit = null;
    let handoffReturn = true;
    const windowObj = {
        reactChatWindowHost: {},
        __nekoDesktopCompactBallHandoff: {
            requestCollapseHandoff(opts) {
                handoffCommit = opts && opts.commit;
                return handoffReturn;
            },
        },
        __appReactChatWindowParts: {
            isMinimizeTransitioning: false,
            getCurrentChatSurfaceMode: () => 'compact',
            rememberCompactMinimizeBallTargetAnchor: () => {},
            isElectronChatWindow: () => true,
            setChatSurfaceMode(mode, opts) {
                modeCalls.push({ mode, opts });
            },
        },
    };
    const sandbox = {
        window: windowObj,
        document: {
            querySelector: () => null,
            querySelectorAll: () => [],
        },
        CustomEvent: function CustomEvent(type, init) {
            this.type = type;
            this.detail = init && init.detail;
        },
        Number,
        Math,
        JSON,
        Array,
        Object,
        Date,
    };

    loadClassicScript('static/app/app-react-chat-window/message-bundle-actions-and-prompts.js', sandbox);
    const I = windowObj.__appReactChatWindowParts;

    // 1. Desktop handoff accepted: does NOT synchronously unmount / switch to minimized before commit()
    assert.equal(I.handleCompactMinimizeRequest(), true);
    assert.equal(modeCalls.length, 0);
    assert.equal(typeof handoffCommit, 'function');

    // 1b. If window closes before desktop commit arrives (compactMinimizeCancelSeq increments), late commit is ignored
    I.compactMinimizeCancelSeq += 1;
    handoffCommit({ fallbackToLegacy: false });
    assert.equal(modeCalls.length, 0, 'late commit after window close must be ignored');

    // Re-trigger handoff with fresh cancelSeq
    assert.equal(I.handleCompactMinimizeRequest(), true);

    // 2. Host calls commit() after external ball reveals: passes desktopBallAlreadyTakenOver=true
    handoffCommit({ fallbackToLegacy: false });
    assert.equal(modeCalls.length, 1);
    assert.equal(modeCalls[0].mode, 'minimized');
    assert.equal(modeCalls[0].opts.desktopBallAlreadyTakenOver, true);

    // 3. Fallback commit ({ fallbackToLegacy: true }) sets desktopBallAlreadyTakenOver=false
    handoffCommit({ fallbackToLegacy: true });
    assert.equal(modeCalls.length, 2);
    assert.equal(modeCalls[1].opts.desktopBallAlreadyTakenOver, false);

    // 4. When handoff returns false (e.g. Native Wayland self-ball), immediately falls back
    handoffReturn = false;
    assert.equal(I.handleCompactMinimizeRequest(), true);
    assert.equal(modeCalls.length, 3);
    assert.equal(modeCalls[2].mode, 'minimized');
    assert.equal(modeCalls[2].opts.desktopBallAlreadyTakenOver, undefined);

    // 5. When desktop requestCollapseHandoff throws, catches and falls back cleanly without breaking rAF
    windowObj.__nekoDesktopCompactBallHandoff.requestCollapseHandoff = () => {
        throw new Error('bridge exploded');
    };
    assert.equal(I.handleCompactMinimizeRequest(), true);
    assert.equal(modeCalls.length, 4);
    assert.equal(modeCalls[3].mode, 'minimized');
    assert.equal(modeCalls[3].opts.desktopBallAlreadyTakenOver, undefined);

    // 6. When isMinimizeTransitioning is already true, returns false so CompactYarnFold exits collapsing phase
    I.isMinimizeTransitioning = true;
    assert.equal(I.handleCompactMinimizeRequest(), false);
    assert.equal(modeCalls.length, 4);
});

function createDesktopHandoffHost() {
    const window = { addEventListener() {}, dispatchEvent() {} };
    const document = { body: { classList: { add() {}, remove() {} } } };
    const overlay = { hidden: false };
    loadClassicScript('static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js', { window });
    loadClassicScript('static/app/app-react-chat-window/bootstrap-03-launch-coordinator.js', { window, document, Event });
    loadClassicScript('static/app/app-react-chat-window/message-bundle-actions-and-prompts.js', { window });
    loadClassicScript('static/app/app-react-chat-window/minimize-and-idle-dock.js', { window, document, Event });
    const host = window.__appReactChatWindowParts;
    const shell = {
        classList: { remove() {} },
        style: { removeProperty(name) { delete this[name]; } },
    };
    Object.assign(host, {
        state: { chatSurfaceMode: 'compact', _galgameRequestSeq: 0 },
        getShell: () => shell,
        getOverlay: () => overlay,
        hideIdleCat1CompactMirror() {},
        stopCompactMinimizeBallTracking() {},
        clearMobileContentCap() {},
        ensureBundleLoaded: async () => {},
        mountWindow: () => true,
        shouldDelayCompactSurfaceOpenForModel: () => false,
        syncCompactSurfaceAnchor() {},
        scheduleCompactMinimizeBallTracking() {},
        scheduleMobileContentLayout() {},
        isElectronChatWindow: () => true,
        coerceChatSurfaceModeForHost: mode => mode,
        getCurrentChatSurfaceMode: () => host.shellStateMachine.getSurfaceMode(),
        rememberCompactMinimizeBallTargetAnchor() {},
        resetCompactChatState() {},
        syncGoodbyeComposerHidden() {},
        requestGoodbyeComposerHiddenState() {},
        persistChatSurfaceModePreference() {},
        seedCompactSurfaceAnchorForRender() {},
        renderWindow() {},
        syncChatSurfaceModeUI() {},
        dispatchHostEvent() {},
    });
    host.shellStateMachine.bindHostParts(host);

    function minimize(takenOver) {
        shell.style.opacity = '0';
        window.__nekoDesktopCompactBallHandoff = {
            requestCollapseHandoff({ commit }) {
                commit({ fallbackToLegacy: !takenOver });
                return true;
            },
        };
        assert.equal(host.handleCompactMinimizeRequest(), true);
        assert.equal(host.getCurrentChatSurfaceMode(), 'minimized');
        assert.equal(shell.style.opacity, takenOver ? '0' : undefined);
    }
    return { host, shell, overlay, minimize };
}

test('desktop ball takeover keeps the chat shell hidden until restore, unlike fallback minimize', () => {
    const { host, shell, minimize } = createDesktopHandoffHost();
    for (const takenOver of [true, true, false]) {
        minimize(takenOver);
        host.setChatSurfaceMode('compact');
        assert.equal(shell.style.opacity, undefined);
    }
});

test('closing after desktop ball takeover leaves the reopened compact chat visible', async () => {
    const { host, shell, overlay, minimize } = createDesktopHandoffHost();
    minimize(true);
    host.closeWindow();
    assert.equal(overlay.hidden, true);

    host.openWindow();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(overlay.hidden, false);
    assert.equal(host.getCurrentChatSurfaceMode(), 'compact');
    assert.equal(shell.style.opacity, undefined);
});
