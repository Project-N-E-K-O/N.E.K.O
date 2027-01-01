const assert = require('node:assert/strict');
const { expandInitDomains } = require('../tests/support/shell-template.cjs');
const fs = require('node:fs');
const path = require('node:path');
const { hasOrderedDirectorScripts, readDirectorSource } = require('./yui-guide-director-test-parts.cjs');
const test = require('node:test');
const vm = require('node:vm');
const {
    domainSourcePaths,
    readJsParts,
    readMigratedPartSource,
    runMigratedPartInContext,
    transpileTsSource,
} = require('./app-part-test-utils.cjs');

function loadResistanceControllers() {
    const context = vm.createContext({ window: {}, module: { exports: {} }, console, setTimeout, clearTimeout });
    context.window.NekoGuideCore = runMigratedPartInContext('frontend/app-shell/src/entries/guide-core.ts', context);
    const filename = path.join(__dirname, 'tutorial/visual/resistance-controllers.js');
    vm.runInContext(fs.readFileSync(filename, 'utf8'), context, { filename });
    assert.equal(context.window.TutorialResistanceControllers, context.module.exports);
    return context.module.exports;
}

let cachedInterpageContractSource = null;
function readInterpageContractSource() {
    if (cachedInterpageContractSource === null) {
        const dir = path.join(repoRoot, 'static', 'app/app-interpage');
        cachedInterpageContractSource = domainSourcePaths(dir, { repoRoot })
            .map((partPath) => transpileTsSource(
                fs.readFileSync(partPath, 'utf8'),
                partPath,
                { repoRoot, format: 'esm' }
            ))
            .join('\n')
            .replace(/\brt\./g, '')
            .replace(
                /(\bfunction\s+[A-Za-z_$][\w$]*\s*)\(([^()]*\n[^()]*)\)/g,
                (_match, head, params) => `${head}(${params.replace(/\s+/g, ' ').trim().replace(/,\s*$/, '')})`
            );
    }
    return cachedInterpageContractSource;
}

function sliceBetween(source, startPattern, endPattern) {
    const startMatch = startPattern instanceof RegExp
        ? startPattern.exec(source)
        : (() => {
            const index = source.indexOf(startPattern);
            return index === -1 ? null : { index };
        })();
    assert.ok(startMatch, `missing start marker: ${startPattern}`);
    const tail = source.slice(startMatch.index);
    const endMatch = endPattern instanceof RegExp
        ? endPattern.exec(tail.slice(1))
        : (() => {
            const index = tail.indexOf(endPattern, 1);
            return index === -1 ? null : { index: index - 1 };
        })();
    assert.ok(endMatch, `missing end marker: ${endPattern}`);
    return tail.slice(0, 1 + endMatch.index);
}

const guideHelpers = require('./tutorial/core/guide-helpers.js');
const scopedResources = require('./tutorial/core/scoped-resources.js');
const bridgeCommandBus = require('./tutorial/core/bridge-command-bus.js');
const targetGeometryRegistry = require('./tutorial/core/target-geometry-registry.js');
const chatWindowAdapter = require('./tutorial/core/chat-window-adapter.js');
const commandRegistry = require('./tutorial/core/command-registry.js');
const scriptNormalizer = require('./tutorial/core/script-normalizer.js');
const timelineEngine = require('./tutorial/core/timeline-engine.js');
const visualRuntime = require('./tutorial/core/visual-runtime.js');
const ghostCursorController = require('./tutorial/visual/ghost-cursor-controller.js');
const overlayRenderer = require('./tutorial/visual/overlay-renderer.js');
const common = require('./tutorial/yui-guide/common.js');
const repoRoot = path.resolve(__dirname, '..');
const dayGuideFiles = [
    'tutorial/yui-guide/days/day1-home-guide.js',
    'tutorial/yui-guide/days/day2-screen-voice-guide.js',
    'tutorial/yui-guide/days/day3-interaction-guide.js',
    'tutorial/yui-guide/days/day4-companion-guide.js',
    'tutorial/yui-guide/days/day5-personalization-guide.js',
    'tutorial/yui-guide/days/day6-agent-guide.js'
];

function getBalancedBlockFrom(source, startIndex) {
    const openBraceIndex = source.indexOf('{', startIndex);
    assert.notEqual(openBraceIndex, -1, 'expected block opening brace');
    let depth = 0;
    for (let index = openBraceIndex; index < source.length; index += 1) {
        if (source[index] === '{') {
            depth += 1;
        } else if (source[index] === '}') {
            depth -= 1;
            if (depth === 0) {
                return source.slice(startIndex, index + 1);
            }
        }
    }
    assert.fail('expected balanced block closing brace');
}

test('common guide helpers freeze config, register guides, and create locale audio maps', () => {
    const win = {};
    const nested = { day: 3, child: { label: 'x' } };

    assert.equal(common.deepFreeze(nested), nested);
    assert.equal(Object.isFrozen(nested), true);
    assert.equal(Object.isFrozen(nested.child), true);

    common.registerGuide(nested, { window: win, day1Alias: true });
    assert.equal(win.YuiGuideDailyGuides[3], nested);
    assert.equal(win.YuiGuideDay1HomeGuide, nested);

    assert.deepEqual(common.audioFilesForAllLocales('line.mp3'), {
        zh: 'line.mp3',
        ja: 'line.mp3',
        en: 'line.mp3',
        ko: 'line.mp3',
        ru: 'line.mp3'
    });
});

test('PC overlay state keeps cursor payload during click effect spotlight refreshes', () => {
    let now = 1000;
    const store = overlayRenderer.createPcOverlayCompleteStateStore({
        now: () => now,
        defaultCursorClickVisibleMs: 420
    });

    const clickPayload = store.applyPatch({
        cursor: {
            visible: true,
            x: 100,
            y: 120,
            durationMs: 0,
            effect: 'click'
        }
    });
    assert.equal(clickPayload.cursor.effect, 'click');

    now += 120;
    const spotlightDuringClickPayload = store.applyPatch({
        spotlights: [{ id: 'primary-0', kind: 'primary', shape: 'circle', x: 10, y: 20, width: 30, height: 30 }]
    });
    assert.equal(spotlightDuringClickPayload.cursor.effect, 'click');
    assert.equal(spotlightDuringClickPayload.cursor.x, 100);
    assert.equal(spotlightDuringClickPayload.cursor.y, 120);

    now += 500;
    const spotlightAfterClickPayload = store.applyPatch({
        spotlights: [{ id: 'primary-0', kind: 'primary', shape: 'circle', x: 12, y: 22, width: 30, height: 30 }]
    });
    assert.equal(spotlightAfterClickPayload.cursor.effect, undefined);
    assert.equal(spotlightAfterClickPayload.cursor.x, 100);
    assert.equal(spotlightAfterClickPayload.cursor.y, 120);
});

test('common helper relays PC system cursor visibility and logs relay failures', () => {
    const chatRelays = [];
    const petRelays = [];
    const channelMessages = [];
    const warnings = [];
    const nativeCursorCalls = [];
    const storage = new Map([['yuiGuidePcOverlayRunId', 'run-cursor']]);
    const localStorage = {
        getItem(key) {
            return storage.get(key) || null;
        }
    };
    const consoleApi = {
        warn(...args) {
            warnings.push(args);
        }
    };
    const consumeCursorVisibilityMessage = (message) => {
        if (!message || message.action !== 'yui_guide_system_cursor_visibility') {
            return;
        }
        nativeCursorCalls.push(message.hidden === true ? 'hideNativeCursor' : 'restoreNativeCursor');
    };

    common.syncPcSystemCursorHidden(true, 'tutorial-started', {
        localStorage,
        nekoTutorialOverlay: {
            relayToChat(message) {
                chatRelays.push(message);
            },
            relayToPet(message) {
                petRelays.push(message);
            }
        },
        channel: {
            postMessage(message) {
                channelMessages.push(message);
            }
        },
        console: consoleApi
    });

    assert.equal(chatRelays.length, 1);
    assert.equal(petRelays.length, 1);
    assert.equal(channelMessages.length, 1);
    assert.deepEqual(chatRelays[0], petRelays[0]);
    assert.deepEqual(chatRelays[0], channelMessages[0]);
    assert.equal(chatRelays[0].action, 'yui_guide_system_cursor_visibility');
    assert.equal(chatRelays[0].hidden, true);
    assert.equal(chatRelays[0].tutorialRunId, 'run-cursor');
    assert.equal(chatRelays[0].reason, 'tutorial-started');
    assert.equal(typeof chatRelays[0].timestamp, 'number');
    assert.equal(warnings.length, 0);
    consumeCursorVisibilityMessage(chatRelays[0]);

    common.syncPcSystemCursorHidden(false, 'destroy', {
        localStorage,
        nekoTutorialOverlay: {
            relayToChat(message) {
                chatRelays.push(message);
            },
            relayToPet(message) {
                petRelays.push(message);
            }
        },
        channel: {
            postMessage(message) {
                channelMessages.push(message);
            }
        },
        console: consoleApi
    });

    assert.equal(chatRelays[1].hidden, false);
    assert.equal(chatRelays[1].reason, 'destroy');
    consumeCursorVisibilityMessage(chatRelays[1]);
    assert.deepEqual(nativeCursorCalls, [
        'hideNativeCursor',
        'restoreNativeCursor'
    ]);
    assert.equal(warnings.length, 0);

    const relayError = new Error('relay failed');
    const petError = new Error('pet failed');
    const channelError = new Error('channel failed');
    common.syncPcSystemCursorHidden(false, 'destroy', {
        localStorage,
        nekoTutorialOverlay: {
            relayToChat() {
                throw relayError;
            },
            relayToPet() {
                throw petError;
            }
        },
        channel: {
            postMessage() {
                throw channelError;
            }
        },
        console: consoleApi
    });

    assert.deepEqual(warnings.map((entry) => entry[1]), [
        'relayToChat',
        'relayToPet',
        'nekoBroadcastChannel'
    ]);
    assert.deepEqual(warnings.map((entry) => entry[2]), [
        relayError,
        petError,
        channelError
    ]);
});

test('common helper relays temporary PC system cursor reveal duration', () => {
    const chatRelays = [];
    const petRelays = [];
    const channelMessages = [];
    const storage = new Map([['yuiGuidePcOverlayRunId', 'run-cursor']]);
    const localStorage = {
        getItem(key) {
            return storage.get(key) || null;
        }
    };

    common.syncPcSystemCursorTemporaryReveal(2000, 'interrupt_resist_light', {
        localStorage,
        nekoTutorialOverlay: {
            relayToChat(message) {
                chatRelays.push(message);
            },
            relayToPet(message) {
                petRelays.push(message);
            }
        },
        channel: {
            postMessage(message) {
                channelMessages.push(message);
            }
        }
    });

    assert.equal(chatRelays.length, 2);
    assert.deepEqual(chatRelays[0], petRelays[0]);
    assert.deepEqual(chatRelays[0], channelMessages[0]);
    assert.equal(chatRelays[0].action, 'yui_guide_system_cursor_visibility');
    assert.equal(chatRelays[0].hidden, false);
    assert.equal(chatRelays[0].tutorialRunId, 'run-cursor');
    assert.equal(chatRelays[0].reason, 'interrupt_resist_light');
    assert.equal(typeof chatRelays[0].timestamp, 'number');
    assert.equal(chatRelays[1].action, 'yui_guide_system_cursor_temporary_reveal');
    assert.equal(chatRelays[1].durationMs, 2000);
    assert.equal(chatRelays[1].tutorialRunId, 'run-cursor');
    assert.equal(chatRelays[1].reason, 'interrupt_resist_light');
    assert.equal(typeof chatRelays[1].timestamp, 'number');
});

test('common helper relays angry exit reveal after temporary PC cursor reveal', () => {
    const chatRelays = [];
    const storage = new Map([['yuiGuidePcOverlayRunId', 'run-cursor']]);
    const relayOptions = {
        localStorage: {
            getItem(key) {
                return storage.get(key) || null;
            }
        },
        nekoTutorialOverlay: {
            relayToChat(message) {
                chatRelays.push(message);
            }
        }
    };

    common.syncPcSystemCursorTemporaryReveal(2000, 'interrupt_resist_light', relayOptions);
    common.syncPcSystemCursorHidden(false, 'interrupt_angry_exit', relayOptions);

    assert.deepEqual(chatRelays.map((message) => [message.action, message.hidden, message.reason]), [
        ['yui_guide_system_cursor_visibility', false, 'interrupt_resist_light'],
        ['yui_guide_system_cursor_temporary_reveal', undefined, 'interrupt_resist_light'],
        ['yui_guide_system_cursor_visibility', false, 'interrupt_angry_exit']
    ]);
    assert.equal(chatRelays[2].tutorialRunId, 'run-cursor');
});

test('common helper relays PC tutorial lifecycle start before cursor visibility', () => {
    const chatRelays = [];
    const petRelays = [];
    const channelMessages = [];
    const storage = new Map([['yuiGuidePcOverlayRunId', 'run-cursor']]);
    const localStorage = {
        getItem(key) {
            return storage.get(key) || null;
        }
    };

    common.syncPcTutorialLifecycleStarted('tutorial-started', {
        localStorage,
        nekoTutorialOverlay: {
            relayToChat(message) {
                chatRelays.push(message);
            },
            relayToPet(message) {
                petRelays.push(message);
            }
        },
        channel: {
            postMessage(message) {
                channelMessages.push(message);
            }
        }
    });

    assert.equal(chatRelays.length, 1);
    assert.equal(petRelays.length, 1);
    assert.equal(channelMessages.length, 1);
    assert.deepEqual(chatRelays[0], petRelays[0]);
    assert.deepEqual(chatRelays[0], channelMessages[0]);
    assert.equal(chatRelays[0].action, 'yui_guide_tutorial_lifecycle_started');
    assert.equal(chatRelays[0].tutorialRunId, 'run-cursor');
    assert.equal(chatRelays[0].reason, 'tutorial-started');
    assert.equal(typeof chatRelays[0].timestamp, 'number');
});

test('common helper creates a PC overlay run id before tutorial lifecycle start', () => {
    const chatRelays = [];
    const storage = new Map();
    const localStorage = {
        getItem(key) {
            return storage.get(key) || null;
        },
        setItem(key, value) {
            storage.set(key, String(value));
        }
    };

    common.syncPcTutorialLifecycleStarted('tutorial-started', {
        localStorage,
        nekoTutorialOverlay: {
            relayToChat(message) {
                chatRelays.push(message);
            }
        }
    });
    common.syncPcSystemCursorHidden(true, 'tutorial-started', {
        localStorage,
        nekoTutorialOverlay: {
            relayToChat(message) {
                chatRelays.push(message);
            }
        }
    });

    assert.equal(chatRelays.length, 2);
    assert.match(chatRelays[0].tutorialRunId, /^yui-guide-/);
    assert.equal(chatRelays[1].tutorialRunId, chatRelays[0].tutorialRunId);
    assert.equal(localStorage.getItem('yuiGuidePcOverlayRunId'), chatRelays[0].tutorialRunId);
});

test('tutorial start activates PC lifecycle before hiding the system cursor', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const emitBlock = managerSource.split('    emitTutorialStarted(page = this.currentPage, source = this.currentTutorialStartSource, options = {}) {')[1].split(
        '    logTutorialFlow',
        1
    )[0];

    assert.match(emitBlock, /this\.relayYuiGuideTutorialLifecycleStarted\(page,\s*source\);/);
    assert.match(emitBlock, /this\.syncPcSystemCursorHidden\(true, 'tutorial-started'\);/);
    assert.ok(
        emitBlock.indexOf('this.relayYuiGuideTutorialLifecycleStarted(page, source);')
            < emitBlock.indexOf("this.syncPcSystemCursorHidden(true, 'tutorial-started');"),
        'PC tutorial lifecycle start must be relayed before the system cursor hide request'
    );
});

test('guide helpers are exported from a standalone module and re-exported by common', () => {
    const helpersSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/guide-helpers.js'), 'utf8');
    const commonSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/common.js'), 'utf8');

    assert.equal(typeof guideHelpers.deepFreeze, 'function');
    assert.equal(typeof guideHelpers.registerGuide, 'function');
    assert.equal(typeof guideHelpers.audioFilesForAllLocales, 'function');
    assert.equal(typeof common.deepFreeze, 'function');
    assert.equal(typeof common.registerGuide, 'function');
    assert.equal(typeof common.audioFilesForAllLocales, 'function');
    assert.match(helpersSource, /root\.TutorialGuideHelpers = api/);
    assert.match(helpersSource, /function deepFreeze\(value\)/);
    assert.match(helpersSource, /function registerGuide\(config, options\)/);
    assert.match(helpersSource, /function audioFilesForAllLocales\(fileName\)/);
    assert.match(commonSource, /require\('\.\.\/core\/guide-helpers\.js'\)/);
    assert.match(commonSource, /tutorialGuideHelpersApi\.deepFreeze\(value\)/);
    assert.match(commonSource, /tutorialGuideHelpersApi\.registerGuide\(config, options\)/);
    assert.match(commonSource, /tutorialGuideHelpersApi\.audioFilesForAllLocales\(fileName\)/);
    assert.doesNotMatch(commonSource, /Object\.keys\(value\)\.forEach/);
    assert.doesNotMatch(commonSource, /YuiGuideDailyGuides \|\| \{\}/);
});

test('scoped tutorial resources are exported from a standalone module and re-exported by common', () => {
    const scopedSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scoped-resources.js'), 'utf8');
    const commonSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/common.js'), 'utf8');

    assert.equal(typeof scopedResources.createScopedTutorialResources, 'function');
    assert.equal(typeof common.createScopedTutorialResources, 'function');
    assert.match(scopedSource, /root\.TutorialScopedResources = api/);
    assert.match(scopedSource, /function createScopedTutorialResources\(options\)/);
    assert.match(commonSource, /require\('\.\.\/core\/scoped-resources\.js'\)/);
    assert.match(commonSource, /tutorialScopedResourcesApi\.createScopedTutorialResources\(options\)/);
    assert.doesNotMatch(commonSource, /const animationFrames = \[\];/);
});

test('tutorial bridge command bus is exported from a standalone module and re-exported by common', () => {
    const bridgeSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/bridge-command-bus.js'), 'utf8');
    const commonSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/common.js'), 'utf8');

    assert.equal(typeof bridgeCommandBus.createTutorialBridgeCommandBus, 'function');
    assert.equal(typeof common.createTutorialBridgeCommandBus, 'function');
    assert.match(bridgeSource, /root\.TutorialBridgeCommandBus = api/);
    assert.match(bridgeSource, /function createTutorialBridgeCommandBus\(options\)/);
    assert.match(bridgeSource, /DEFAULT_BRIDGE_QUEUE_KEY/);
    assert.match(commonSource, /require\('\.\.\/core\/bridge-command-bus\.js'\)/);
    assert.match(commonSource, /tutorialBridgeCommandBusApi\.createTutorialBridgeCommandBus\(options\)/);
    assert.doesNotMatch(commonSource, /DEFAULT_BRIDGE_QUEUE_KEY/);
    assert.doesNotMatch(commonSource, /function normalizeBridgeMessage\(message/);
});

test('tutorial bridge command bus restores onmessage fallback on unsubscribe', () => {
    const calls = [];
    const previousHandler = (event) => calls.push(['previous', event.data.action]);
    const channel = { onmessage: previousHandler };
    const bus = bridgeCommandBus.createTutorialBridgeCommandBus({
        channelProvider: () => channel
    });

    const unsubscribe = bus.on('guide-action', (message) => {
        calls.push(['listener', message.action]);
    });
    assert.notEqual(channel.onmessage, previousHandler);

    channel.onmessage({ data: { action: 'guide-action' } });
    unsubscribe();

    assert.equal(channel.onmessage, previousHandler);
    channel.onmessage({ data: { action: 'guide-action' } });
    assert.deepEqual(calls, [
        ['previous', 'guide-action'],
        ['listener', 'guide-action'],
        ['previous', 'guide-action']
    ]);
});

test('target geometry registry is exported from a standalone module and re-exported by common', () => {
    const registrySource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/target-geometry-registry.js'), 'utf8');
    const commonSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/common.js'), 'utf8');
    const chatAvatarToolsRegistryBlock = registrySource.split("'chat-avatar-tools': Object.freeze({")[1].split(
        "'chat-avatar-tool-items': Object.freeze({",
        1
    )[0];
    const chatAvatarToolItemsRegistryBlock = registrySource.split("'chat-avatar-tool-items': Object.freeze({")[1].split(
        "'chat-galgame': Object.freeze({",
        1
    )[0];

    assert.equal(typeof targetGeometryRegistry.createTutorialTargetGeometryRegistry, 'function');
    assert.equal(typeof common.createTutorialTargetGeometryRegistry, 'function');
    assert.match(registrySource, /root\.TutorialTargetGeometryRegistry = api/);
    assert.match(registrySource, /function createTutorialTargetGeometryRegistry\(options\)/);
    assert.match(registrySource, /DEFAULT_TARGET_GEOMETRY_ENTRIES/);
    assert.match(registrySource, /'chat-capsule-input'/);
    // 道具直接挂在聊天条外面：先指台词第一个说到的猫爪
    assert.match(chatAvatarToolsRegistryBlock, /\.compact-input-tool-item-avatar\[data-avatar-tool-id="fist"\]/);
    assert.doesNotMatch(chatAvatarToolsRegistryBlock, /\.composer-icon-button\[data-avatar-tool-id\]/);
    // 挨个指的三个按名字找、跟着台词的先后；后面那条是完整聊天窗的道具弹层
    const itemOrder = ['fist', 'lollipop', 'hammer']
        .map(id => chatAvatarToolItemsRegistryBlock.indexOf('.compact-input-tool-item-avatar[data-avatar-tool-id="' + id + '"]'));
    assert.ok(itemOrder.every(index => index >= 0), 'each prop the line talks about needs its own selector');
    assert.deepEqual(itemOrder, [...itemOrder].sort((left, right) => left - right));
    assert.match(chatAvatarToolItemsRegistryBlock, /\.composer-icon-button\[data-avatar-tool-id\]/);
    // 抽屉那一版的弹层、道具页都没了：再指它们就是指空
    assert.doesNotMatch(registrySource, /composer-tool-popover-compact|composer-avatar-tool-quickbar/);
    assert.match(commonSource, /require\('\.\.\/core\/target-geometry-registry\.js'\)/);
    assert.match(commonSource, /tutorialTargetGeometryRegistryApi\.createTutorialTargetGeometryRegistry\(options\)/);
    assert.doesNotMatch(commonSource, /DEFAULT_TARGET_GEOMETRY_ENTRIES/);
    assert.doesNotMatch(commonSource, /function cloneTargetGeometryEntry\(entry\)/);
});

test('chat window adapter is exported from a standalone module and re-exported by common', () => {
    const adapterSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/chat-window-adapter.js'), 'utf8');
    const commonSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/common.js'), 'utf8');

    assert.equal(typeof chatWindowAdapter.createReactChatTutorialHostAdapter, 'function');
    assert.equal(typeof chatWindowAdapter.createChatWindowAdapter, 'function');
    assert.equal(typeof common.createReactChatTutorialHostAdapter, 'function');
    assert.equal(typeof common.createChatWindowAdapter, 'function');
    assert.match(adapterSource, /root\.TutorialChatWindowAdapter = api/);
    assert.match(adapterSource, /function createReactChatTutorialHostAdapter\(options\)/);
    assert.match(adapterSource, /function createChatWindowAdapter\(options\)/);
    assert.match(adapterSource, /setExternalizedChatCompactToolFanOpen/);
    assert.doesNotMatch(adapterSource, /CompactToolWheel/);
    assert.match(commonSource, /require\('\.\.\/core\/chat-window-adapter\.js'\)/);
    assert.match(commonSource, /tutorialChatWindowAdapterApi\.createReactChatTutorialHostAdapter\(options\)/);
    assert.match(commonSource, /tutorialChatWindowAdapterApi\.createChatWindowAdapter\(options\)/);
    assert.doesNotMatch(commonSource, /function callHost\(methodName, args\)/);
    assert.doesNotMatch(commonSource, /rotateExternalizedChatCompactToolWheel/);
});

test('timeline command modules are exported from standalone modules and re-exported by common', () => {
    const commandSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/command-registry.js'), 'utf8');
    const normalizerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/script-normalizer.js'), 'utf8');
    const engineSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/timeline-engine.js'), 'utf8');
    const visualRuntimeSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/visual-runtime.js'), 'utf8');
    const commonSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/common.js'), 'utf8');

    assert.equal(typeof commandRegistry.createTutorialCommandRegistry, 'function');
    assert.equal(typeof scriptNormalizer.normalizeTutorialScene, 'function');
    assert.equal(typeof timelineEngine.createTutorialTimelineEngine, 'function');
    assert.equal(typeof visualRuntime.createTutorialVisualRuntime, 'function');
    assert.equal(typeof common.createTutorialCommandRegistry, 'function');
    assert.equal(typeof common.normalizeTutorialScene, 'function');
    assert.equal(typeof common.createTutorialTimelineEngine, 'function');
    assert.equal(typeof common.createTutorialVisualRuntime, 'function');
    assert.match(commandSource, /root\.TutorialCommandRegistry = api/);
    assert.match(normalizerSource, /root\.TutorialScriptNormalizer = api/);
    assert.match(engineSource, /root\.TutorialTimelineEngine = api/);
    assert.match(visualRuntimeSource, /root\.TutorialVisualRuntime = api/);
    assert.match(commonSource, /require\('\.\.\/core\/command-registry\.js'\)/);
    assert.match(commonSource, /require\('\.\.\/core\/script-normalizer\.js'\)/);
    assert.match(commonSource, /require\('\.\.\/core\/timeline-engine\.js'\)/);
    assert.match(commonSource, /require\('\.\.\/core\/visual-runtime\.js'\)/);
});

test('ghost cursor can use exact timeline durations without display slowdown', async () => {
    const moves = [];
    const cursor = new ghostCursorController.GhostCursorController({
        overlay: {
            moveCursorTo(x, y, options) {
                moves.push({ x, y, durationMs: options.durationMs });
                return Promise.resolve(true);
            }
        }
    });

    await cursor.moveToPoint(10, 20, { durationMs: 760 });
    await cursor.moveToPoint(30, 40, { durationMs: 760, exactDuration: true });

    assert.ok(moves[0].durationMs > 760);
    assert.deepEqual(moves[1], { x: 30, y: 40, durationMs: 760 });
});

test('scoped tutorial resources remove listeners and clear timers on destroy', () => {
    const calls = [];
    const timerCalls = [];
    const fakeTarget = {
        addEventListener(type, handler, options) {
            calls.push(['add', type, handler, options]);
        },
        removeEventListener(type, handler, options) {
            calls.push(['remove', type, handler, options]);
        }
    };
    const fakeWindow = {
        setTimeout(callback, delayMs) {
            timerCalls.push(['set', callback, delayMs]);
            return 42;
        },
        clearTimeout(timerId) {
            timerCalls.push(['clear', timerId]);
        },
        setInterval(callback, delayMs) {
            timerCalls.push(['setInterval', callback, delayMs]);
            return 77;
        },
        clearInterval(timerId) {
            timerCalls.push(['clearInterval', timerId]);
        },
        requestAnimationFrame(callback) {
            timerCalls.push(['requestAnimationFrame', callback]);
            return 88;
        },
        cancelAnimationFrame(frameId) {
            timerCalls.push(['cancelAnimationFrame', frameId]);
        }
    };
    const resources = common.createScopedTutorialResources({ window: fakeWindow });
    const handler = () => {};
    const options = { capture: true };

    resources.addEventListener(fakeTarget, 'click', handler, options);
    resources.setTimeout(() => {}, 120);
    resources.setInterval(() => {}, 240);
    resources.requestAnimationFrame(() => {});
    resources.destroy();
    resources.destroy();

    assert.deepEqual(calls, [
        ['add', 'click', handler, options],
        ['remove', 'click', handler, options]
    ]);
    assert.deepEqual(timerCalls, [
        ['set', timerCalls[0][1], 120],
        ['setInterval', timerCalls[1][1], 240],
        ['requestAnimationFrame', timerCalls[2][1]],
        ['cancelAnimationFrame', 88],
        ['clearInterval', 77],
        ['clear', 42]
    ]);
});

test('tutorial bridge command bus queues and posts valid command messages', () => {
    const storage = new Map();
    const postedMessages = [];
    const relayedMessages = [];
    const petRelays = [];
    const warnings = [];
    const listeners = [];
    const fakeWindow = {
        Date: {
            now() {
                return 123456;
            }
        },
        localStorage: {
            getItem(key) {
                return storage.has(key) ? storage.get(key) : null;
            },
            setItem(key, value) {
                storage.set(key, value);
            },
            removeItem(key) {
                storage.delete(key);
            }
        },
        console: {
            warn(...args) {
                warnings.push(args);
            }
        }
    };
    fakeWindow.localStorage.setItem('yuiGuidePcOverlayRunId', 'run-7');
    const bus = common.createTutorialBridgeCommandBus({
        window: fakeWindow,
        storageKey: 'queue-key',
        queueLimit: 3,
        nativeRelayProvider: () => ({
            relayToChat(message) {
                relayedMessages.push(message);
            },
            relayToPet(message) {
                petRelays.push(message);
            }
        }),
        channelProvider: () => ({
            postMessage(message) {
                postedMessages.push(message);
            },
            addEventListener(type, handler) {
                listeners.push(['add', type, handler]);
            },
            removeEventListener(type, handler) {
                listeners.push(['remove', type, handler]);
            }
        })
    });

    assert.equal(bus.post({ action: 'yui_guide_append_chat_message', id: 'a' }), true);
    assert.equal(bus.post({
        action: 'yui_guide_update_chat_message',
        id: 'b',
        tutorialRunId: 'custom'
    }, { bypassDedup: true }), true);
    assert.equal(bus.post({ action: 'yui_guide_clear_chat_messages', id: 'c' }), true);
    assert.equal(bus.post({ action: 'tutorial_chat_identity_override', id: 'identity', active: true }), true);
    assert.equal(bus.post({ id: 'invalid' }), false);

    // C6: dead localStorage queue writes are retired; messages go strictly over channel/nativeRelay.
    assert.equal(storage.has('queue-key'), false);
    assert.deepEqual(bus.readQueue(), []);
    assert.equal(postedMessages.length, 4);
    assert.equal(postedMessages[1].tutorialRunId, 'custom');
    assert.equal(postedMessages[1].timestamp, 123456);
    assert.equal(postedMessages[1].bypassDedup, true);
    assert.equal(postedMessages[2].tutorialRunId, 'run-7');
    assert.equal(postedMessages[2].timestamp, 123456);
    assert.equal(postedMessages[3].tutorialRunId, 'run-7');
    assert.equal(postedMessages[3].timestamp, 123456);
    assert.equal(relayedMessages.length, 4);
    assert.equal(warnings.length, 0);

    assert.equal(bus.postToPet('yui_guide_pet_ping', { id: 'pet-a' }), true);
    assert.equal(postedMessages.length, 5);
    assert.equal(postedMessages[4].action, 'yui_guide_pet_ping');
    assert.equal(petRelays.length, 1);
    assert.equal(petRelays[0].action, 'yui_guide_pet_ping');
    assert.equal(petRelays[0].id, 'pet-a');
    assert.equal(petRelays[0].tutorialRunId, 'run-7');

    // clearQueue still removes stale legacy localStorage keys left by older builds.
    storage.set('queue-key', JSON.stringify([{ action: 'legacy' }]));
    assert.equal(typeof bus.clearQueue, 'function');
    bus.clearQueue();
    assert.equal(storage.has('queue-key'), false);
    assert.deepEqual(bus.readQueue(), []);

    // Respect { ok: false } returned by CrossWindowBus adapters instead of treating as posted.
    const failingBus = common.createTutorialBridgeCommandBus({
        window: fakeWindow,
        storageKey: 'queue-key',
        channelProvider: () => ({
            postMessage() {
                return { ok: false, reason: 'transport-unavailable' };
            }
        })
    });
    assert.equal(failingBus.post({ action: 'yui_guide_append_chat_message', id: 'fail-1' }), false);
    assert.equal(failingBus.postToPet('yui_guide_pet_ping', { id: 'fail-pet' }), false);
    assert.equal(storage.has('queue-key'), false);

    const off = bus.on('yui_guide_append_chat_message', () => {});
    assert.equal(typeof off, 'function');
    assert.equal(listeners[0][0], 'add');
    off();
    assert.equal(listeners[1][0], 'remove');
});

test('target geometry registry and chat window adapter expose phase two boundaries', () => {
    assert.equal(typeof common.createTutorialTargetGeometryRegistry, 'function');
    assert.equal(typeof common.createReactChatTutorialHostAdapter, 'function');
    assert.equal(typeof common.createChatWindowAdapter, 'function');

    const registry = common.createTutorialTargetGeometryRegistry();
    const capsule = registry.resolve('chat-capsule-input');
    assert.equal(capsule.externalKind, 'capsule-input');
    assert.equal(capsule.fallbackGroup, 'chat-input');
    assert.ok(capsule.localSelectors.length > 0, 'localSelectors must be non-empty');
    assert.ok(capsule.localSelectors[0].includes('capsuleBody'));
    assert.ok(capsule.localSelectors.some((selector) => selector.includes('capsuleBody')));
    assert.equal(registry.getExternalKind('chat-galgame'), 'galgame');
    assert.equal(typeof registry.getByExternalKind, 'function');
    assert.equal(registry.getByExternalKind('capsule-input').key, 'chat-capsule-input');
    assert.equal(registry.getByExternalKind('galgame').shape, 'rounded-rect');

    const localTarget = { id: 'local-capsule' };
    const hostCalls = [];
    const reactHostAdapter = common.createReactChatTutorialHostAdapter({
        host: {
            setHomeTutorialInputLocked(locked, reason) {
                hostCalls.push(['lockInput', locked, reason]);
            },
            setHomeTutorialInteractionLocked(locked, reason) {
                hostCalls.push(['buttons', locked, reason]);
            },
            setAvatarToolMenuOpen(open, reason) {
                hostCalls.push(['avatarMenu', open, reason]);
            },
            setCompactToolFanOpen(open, reason) {
                hostCalls.push(['toolFan', open, reason]);
            },
            setCompactHistoryOpen(open, reason) {
                hostCalls.push(['history', open, reason]);
            }
        }
    });
    const localAdapter = common.createChatWindowAdapter({
        mode: 'local',
        registry,
        reactHostAdapter,
        resolveLocalTarget(key) {
            return key === 'chat-capsule-input' ? localTarget : null;
        }
    });
    assert.equal(localAdapter.resolveTarget('chat-capsule-input'), localTarget);
    assert.equal(localAdapter.getExternalKind('chat-capsule-input'), 'capsule-input');
    assert.equal(localAdapter.lockInput(true, 'phase2-local'), true);
    assert.equal(localAdapter.setButtonsDisabled(true, 'phase2-local'), true);
    assert.equal(localAdapter.setAvatarToolMenuOpen(true, 'phase2-local'), true);
    assert.equal(localAdapter.setCompactToolFanOpen(true, 'phase2-local'), true);
    assert.equal(localAdapter.setCompactHistoryOpen(true, 'phase2-local'), true);
    assert.equal(localAdapter.rotateCompactToolWheel, undefined);
    assert.equal(localAdapter.setCompactToolWheelIndex, undefined);
    assert.deepEqual(hostCalls, [
        ['lockInput', true, 'phase2-local'],
        ['buttons', true, 'phase2-local'],
        ['avatarMenu', true, 'phase2-local'],
        ['toolFan', true, 'phase2-local'],
        ['history', true, 'phase2-local']
    ]);

    const externalCalls = [];
    const externalAdapter = common.createChatWindowAdapter({
        mode: 'externalized',
        registry,
        interactionTakeover: {
            setExternalizedChatSpotlight(kind) {
                externalCalls.push(['spotlight', kind]);
            },
            setExternalizedChatCursor(kind, options) {
                externalCalls.push(['cursor', kind, options.effect]);
            },
            setExternalizedChatInputLocked(locked, reason) {
                externalCalls.push(['lock', locked, reason]);
            },
            setExternalizedChatButtonsDisabled(disabled) {
                externalCalls.push(['buttons', disabled]);
            },
            setExternalizedChatAvatarToolMenuOpen(open, reason) {
                externalCalls.push(['avatarMenu', open, reason]);
            },
            setExternalizedChatCompactToolFanOpen(open, reason) {
                externalCalls.push(['toolFan', open, reason]);
            },
            setExternalizedChatCompactHistoryOpen(open, reason) {
                externalCalls.push(['history', open, reason]);
            }
        },
        beforeExternalizedSpotlight(kind) {
            externalCalls.push(['beforeSpotlight', kind]);
        }
    });
    assert.equal(externalAdapter.resolveTarget('chat-capsule-input'), null);
    assert.equal(externalAdapter.setSpotlight('chat-capsule-input'), true);
    assert.equal(externalAdapter.setCursor('chat-capsule-input', { effect: 'wobble' }), true);
    assert.equal(externalAdapter.lockInput(true, 'phase2-test'), true);
    assert.equal(externalAdapter.setButtonsDisabled(true, 'phase2-test'), true);
    assert.equal(externalAdapter.setAvatarToolMenuOpen(true, 'phase2-test'), true);
    assert.equal(externalAdapter.setCompactToolFanOpen(true, 'phase2-test'), true);
    assert.equal(externalAdapter.setCompactHistoryOpen(true, 'phase2-test'), true);
    assert.equal(externalAdapter.rotateCompactToolWheel, undefined);
    assert.equal(externalAdapter.setCompactToolWheelIndex, undefined);
    assert.deepEqual(externalCalls, [
        ['beforeSpotlight', 'capsule-input'],
        ['spotlight', 'capsule-input'],
        ['cursor', 'capsule-input', 'wobble'],
        ['lock', true, 'phase2-test'],
        ['buttons', true],
        ['avatarMenu', true, 'phase2-test'],
        ['toolFan', true, 'phase2-test'],
        ['history', true, 'phase2-test']
    ]);

    const hookErrorCalls = [];
    const hookErrorAdapter = common.createChatWindowAdapter({
        mode: 'externalized',
        interactionTakeover: {
            setExternalizedChatSpotlight(kind) {
                hookErrorCalls.push(['spotlight', kind]);
            }
        },
        beforeExternalizedSpotlight() {
            throw new Error('expected-hook-failure');
        }
    });
    const originalWarn = console.warn;
    const hookWarnings = [];
    console.warn = (...args) => hookWarnings.push(args);
    try {
        assert.equal(hookErrorAdapter.setSpotlight('chat-capsule-input'), true);
    } finally {
        console.warn = originalWarn;
    }
    assert.deepEqual(hookErrorCalls, [['spotlight', 'capsule-input']]);
    assert.equal(hookWarnings.length, 1);
});

test('app interpage recognizes explicit Yui guide dedup bypass messages', () => {
    const source = readInterpageContractSource();

    assert.match(source, /function shouldBypassYuiGuideMessageDedup\(action,\s*message\)/);
    assert.match(source, /message\s*&&\s*message\.bypassDedup === true/);
    assert.match(source, /\|\| action === ['"]yui_guide_set_chat_cursor['"]/);
    assert.doesNotMatch(source, /\|\| action === ['"]yui_guide_drag_chat_cursor['"]/);
    assert.doesNotMatch(source, /\|\| action === ['"]yui_guide_arc_chat_cursor['"]/);
    assert.doesNotMatch(source, /action === ['"]yui_guide_set_chat_cursor['"] && !\(message && message\.freezePoint === true\)/);
    assert.match(source, /shouldBypassYuiGuideMessageDedup\(event\.data\.action,\s*event\.data\)/);
});

test('app interpage acknowledges Electron icebreaker hydration after draining startup messages', () => {
    const source = readInterpageContractSource();

    assert.match(
        source,
        /window\.__nekoIcebreakerBridgeReady = true;[\s\S]*?pendingIcebreakerBridgeMessages\.forEach\([\s\S]*?nekoElectronIcebreakerBridge[\s\S]*?send\(\{ action: ['"]icebreaker_page_ready['"] \}\)/
    );
});

test('app interpage sends external chat pet reports through CrossWindowBus', () => {
    const source = readInterpageContractSource();
    const requestIdentityBlock = sliceBetween(
        source,
        /case ['"]request_tutorial_chat_identity['"]: \{/,
        /case ['"]request_avatar['"]:/
    );
    const requestAvatarBlock = sliceBetween(
        source,
        /case ['"]request_avatar['"]: \{/,
        /case ['"]handoff_consumed['"]:/
    );
    const avatarPreviewBlock = sliceBetween(
        source,
        /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]chat-avatar-preview-updated['"]/,
        /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:idle-chat-minimized-state['"]/
    );
    const cursorAnchorBlock = sliceBetween(
        source,
        'function reportYuiGuideChatCursorAnchor',
        'function applyYuiGuideChatCursor'
    );
    const listenersSource = readMigratedPartSource(
        'static/app/app-interpage/listeners-and-api.js',
        { repoRoot, transpile: true }
    );
    const standaloneInit = /^[ \t]*if \(rt\.isStandaloneChatPage\(\)\) \{/m.exec(listenersSource);
    assert.ok(standaloneInit, 'standalone chat must initialize its listeners');
    const standaloneChatBlock = getBalancedBlockFrom(listenersSource, standaloneInit.index).replace(/\brt\./g, '');

    assert.match(source, /function getCrossWindowBus\(\) \{/);
    assert.match(source, /function postYuiGuideMessageToChat\(action,\s*payload,\s*options\) \{/);
    assert.match(source, /postInterpageMessage\(outgoing,\s*\{\s*targetScope:\s*['"]chat['"]\s*\}\)/);
    assert.match(source, /function postYuiGuideMessageToPet\(action,\s*payload,\s*options\) \{/);
    // interpage.test.ts checks the actual bus destination with both native relay outcomes.
    assert.match(source, /case ['"]tutorial_chat_identity_override['"]:/);
    assert.match(source, /applyTutorialChatIdentityOverride\(event\.data\)/);
    assert.match(source, /case ['"]yui_guide_set_chat_input_locked['"]:/);
    assert.match(source, /applyYuiGuideChatInputLocked\(event\.data\.locked === true,\s*event\.data\.reason \|\| ['"]['"]\)/);
    assert.doesNotMatch(source, /YUI_GUIDE_CHAT_BRIDGE_QUEUE_KEY/);
    assert.match(requestIdentityBlock, /postYuiGuideMessageToChat\([\s\S]*['"]tutorial_chat_identity_override['"]/);
    assert.doesNotMatch(requestIdentityBlock, /nekoBroadcastChannel\.postMessage\(Object\.assign\(\{\s*action: ['"]tutorial_chat_identity_override['"]/);
    assert.match(requestAvatarBlock, /postYuiGuideMessageToChat\(['"]avatar_updated['"]/);
    assert.doesNotMatch(requestAvatarBlock, /nekoBroadcastChannel\.postMessage\(\{\s*action: ['"]avatar_updated['"]/);
    assert.match(source, /postYuiGuideMessageToChat\(['"]avatar_capture_result['"]/);
    assert.doesNotMatch(source, /nekoBroadcastChannel\.postMessage\(\{\s*action: ['"]avatar_capture_result['"]/);
    assert.match(avatarPreviewBlock, /postYuiGuideMessageToChat\(['"]avatar_updated['"]/);
    assert.doesNotMatch(avatarPreviewBlock, /nekoBroadcastChannel\.postMessage\(\{\s*action: ['"]avatar_updated['"]/);
    assert.match(cursorAnchorBlock, /postYuiGuideMessageToPet\(['"]yui_guide_chat_cursor_anchor['"],\s*message/);
    assert.doesNotMatch(cursorAnchorBlock, /relayYuiGuideMessageToNative\(['"]pet['"],\s*message\)/);
    assert.doesNotMatch(cursorAnchorBlock, /nekoBroadcastChannel\.postMessage\(message\)/);
    assert.match(standaloneChatBlock, /postYuiGuideMessageToPet\(['"]request_avatar['"]/);
    assert.match(standaloneChatBlock, /postYuiGuideMessageToPet\(['"]request_tutorial_chat_identity['"]/);
    assert.match(standaloneChatBlock, /postYuiGuideMessageToPet\(['"]yui_guide_chat_ready['"]/);
    assert.match(source, /return kind === ['"]input['"] \|\| kind === ['"]capsule-input['"];/);
    assert.match(source, /function preserveYuiGuideChatSpotlightDuringResistance\(kind, pcOverlayRunId\) \{/);
    assert.match(source, /preserveDuringResistance === true[\s\S]*preserveYuiGuideChatSpotlightDuringResistance\(normalizedKind, pcOverlayRunId\)/);
    assert.match(source, /applyYuiGuideChatSpotlight\(message\.kind \|\| ['"]['"], \{[\s\S]*preserveDuringResistance: preserveSpotlightDuringResistance[\s\S]*\}\);\s*scheduleYuiGuideChatInputSpotlightRetry\(message\.kind \|\| ['"]['"], getYuiGuidePcOverlayRunIdFromMessage\(message\)\);/);
    assert.match(source, /applyYuiGuideChatSpotlight\(event\.data\.kind \|\| ['"]['"], \{[\s\S]*preserveDuringResistance: preserveSpotlightDuringResistance[\s\S]*\}\);\s*scheduleYuiGuideChatInputSpotlightRetry\(event\.data\.kind \|\| ['"]['"], spotlightRunId\);/);
    assert.match(standaloneChatBlock, /yuiGuideInterpageResources\.setTimeout\(drainPendingYuiGuideChatBridgeQueue,\s*0\)/);
    assert.match(standaloneChatBlock, /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:config-injected['"]/);
    assert.doesNotMatch(standaloneChatBlock, /window\.setTimeout\(drainPendingYuiGuideChatBridgeQueue/);
    assert.doesNotMatch(standaloneChatBlock, /window\.addEventListener\(['"]neko:config-injected['"]/);
    assert.doesNotMatch(standaloneChatBlock, /relayYuiGuideMessageToNative\(['"]pet['"]/);
});

test('app interpage routes non-guide broadcasts through a shared interpage sender', () => {
    const source = readInterpageContractSource();
    const senderBlock = sliceBetween(
        source,
        'function postInterpageMessage(message, options) {',
        'function stopIdleChatCompactSurfaceHeartbeat'
    );
    const idleActivityBlock = sliceBetween(
        source,
        'function broadcastCrossWindowIdleActivity(source, kind) {',
        /document\.addEventListener\(['"]pointerdown['"]/
    );
    const voiceChatPayloadHelperBlock = sliceBetween(
        source,
        'function postVoiceChatComposerHiddenPayload(payload) {',
        'function requestVoiceChatComposerHiddenState('
    );
    const voiceChatBlock = sliceBetween(
        source,
        'function syncVoiceChatComposerHidden(hidden) {',
        'getCurrentCharacterName = getCurrentCharacterName;'
    );
    const handoffForwardBlock = sliceBetween(
        source,
        /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:yui-guide:handoff-sent['"]/,
        /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]chat-avatar-preview-updated['"]/
    );
    const icebreakerBlock = sliceBetween(
        source,
        'function postIcebreakerBridgeEvent(action, payload) {',
        'function relayYuiGuideMessageToNative'
    );
    const compactStateForwardBlock = sliceBetween(
        source,
        'function relayIdleChatMinimizedState(evt) {',
        'if (isStandaloneChatPage()) {'
    );

    assert.match(senderBlock, /nekoBroadcastChannel\.postMessage\(message\)/);
    assert.match(senderBlock, /window\.opener\.postMessage\(message,\s*window\.location\.origin\)/);
    assert.match(idleActivityBlock, /postInterpageMessage\(payload,\s*\{ openerFallback: true \}\);/);
    assert.match(voiceChatPayloadHelperBlock, /postInterpageMessage\(payload\)/);
    assert.doesNotMatch(voiceChatPayloadHelperBlock, /nekoBroadcastChannel\.postMessage/);
    assert.match(voiceChatBlock, /postVoiceChatComposerHiddenPayload\(\{/);
    assert.doesNotMatch(voiceChatBlock, /nekoBroadcastChannel\.postMessage/);
    assert.match(handoffForwardBlock, /postInterpageMessage\(\{/);
    assert.doesNotMatch(handoffForwardBlock, /window\.addEventListener\(['"]neko:yui-guide:handoff-sent['"]/);
    // Icebreaker bridge fans out across BroadcastChannel, storage, and Electron IPC
    // independently so delivery survives unavailable BroadcastChannel or isolated windows.
    assert.match(icebreakerBlock, /nekoBroadcastChannel\.postMessage\(message\)/);
    assert.match(icebreakerBlock, /localStorage\.setItem\(ICEBREAKER_BRIDGE_STORAGE_KEY,\s*JSON\.stringify\(message\)\)/);
    assert.match(icebreakerBlock, /window\.nekoElectronIcebreakerBridge[\s\S]*electronBridge\.send\(message\)/);
    assert.match(compactStateForwardBlock, /(?:var|const) payload = Object\.assign\(\{[\s\S]*action:\s*['"]idle_chat_minimized_state['"]/);
    assert.match(compactStateForwardBlock, /postInterpageMessage\(payload\)/);
    assert.doesNotMatch(compactStateForwardBlock, /nekoBroadcastChannel\.postMessage/);
    assert.match(
        compactStateForwardBlock,
        /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:idle-chat-minimized-state['"],\s*relayIdleChatMinimizedState\)/
    );
});

test('app interpage routes Yui guide timers and local listeners through scoped resources', () => {
    const source = readInterpageContractSource();
    const helperBlock = sliceBetween(
        source,
        'function createAppInterpageScopedResources() {',
        'function isDuplicateMessage('
    );
    const heartbeatBlock = sliceBetween(
        source,
        'function stopIdleChatCompactSurfaceHeartbeat() {',
        'function syncIdleChatCompactSurfaceHeartbeat(payload) {'
    );
    const chatFlushBlock = sliceBetween(
        source,
        'function scheduleYuiGuideChatMessageFlush(delay) {',
        'function flushPendingYuiGuideChatMessages() {'
    );
    const icebreakerFlushBlock = sliceBetween(
        source,
        'function scheduleIcebreakerBridgeFlush(delay) {',
        'function queueIcebreakerBridgeAction(action) {'
    );
    const storageBridgeBlock = sliceBetween(
        source,
        'function handleYuiGuideRelayedWindowMessage(event) {',
        'nextIdleChatLifecycleSequence = nextIdleChatLifecycleSequence;'
    );
    const cursorRelayListenerBlock = sliceBetween(
        source,
        /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:tutorial-overlay-relay['"]/,
        'function clearYuiGuidePcOverlayBridgeState('
    );
    const relayListenerBlock = sliceBetween(
        source,
        /if \(nekoBroadcastChannel && typeof handleNekoBroadcastMessage === ['"]function['"]\) \{/,
        'function cleanupAppInterpageTransientResources() {'
    );
    const clearSpotlightBlock = sliceBetween(
        source,
        'function clearYuiGuideChatSpotlightTracking() {',
        'function scheduleYuiGuideChatInputSpotlightRetry(kind, pcOverlayRunId) {'
    );
    const spotlightRetryBlock = sliceBetween(
        source,
        'function scheduleYuiGuideChatInputSpotlightRetry(kind, pcOverlayRunId) {',
        'function ensureYuiGuideChatSpotlightTracking(pcOverlayRunId) {'
    );
    const spotlightTrackingBlock = sliceBetween(
        source,
        'function ensureYuiGuideChatSpotlightTracking(pcOverlayRunId) {',
        'function updateYuiGuideChatSpotlight(kind, pcOverlayRunId) {'
    );
    const spotlightApplyBlock = sliceBetween(
        source,
        'function applyYuiGuideChatSpotlight(kind, options) {',
        'function applyYuiGuideChatCursorRelay('
    );
    const preserveSpotlightBlock = sliceBetween(
        spotlightApplyBlock,
        'if (normalizedKind && options && options.preserveDuringResistance === true) {',
        /if \(\s*!normalizedKind/
    );
    const pagehideCleanupBlock = sliceBetween(
        source,
        'function cleanupAppInterpageTransientResources() {',
        'function restoreIdleChatCompactSurfaceAfterPageShow('
    );
    const scopedListenerBlock = sliceBetween(
        source,
        /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:yui-guide:handoff-sent['"]/,
        'if (isStandaloneChatPage()) {'
    );

    assert.match(source, /yuiGuideInterpageResources = createAppInterpageScopedResources\(\);/);
    assert.match(source, /yuiGuideChatSpotlightResources = createAppInterpageScopedResources\(\);/);
    assert.match(helperBlock, /window\.YuiGuideCommon[\s\S]*createScopedTutorialResources/);
    assert.match(helperBlock, /setTimeout: setScopedTimeout/);
    assert.match(helperBlock, /setInterval: setScopedInterval/);
    assert.match(helperBlock, /destroy(?:: destroy)?[,\s}]/);

    assert.match(heartbeatBlock, /yuiGuideInterpageResources\.clearInterval\(idleChatCompactSurfaceHeartbeatTimer\)/);
    assert.match(heartbeatBlock, /idleChatCompactSurfaceHeartbeatTimer = yuiGuideInterpageResources\.setInterval\(/);
    assert.doesNotMatch(heartbeatBlock, /window\.setInterval\(/);
    assert.match(chatFlushBlock, /_yuiGuideChatFlushTimer = yuiGuideInterpageResources\.setTimeout\(/);
    assert.doesNotMatch(chatFlushBlock, /_yuiGuideChatFlushTimer = setTimeout\(/);
    assert.match(icebreakerFlushBlock, /_icebreakerBridgeFlushTimer = yuiGuideInterpageResources\.setTimeout\(/);
    assert.match(icebreakerFlushBlock, /yuiGuideInterpageResources\.clearTimeout\(_icebreakerBridgeFlushTimer\)/);
    assert.doesNotMatch(icebreakerFlushBlock, /_icebreakerBridgeFlushTimer = setTimeout\(/);
    assert.match(
        relayListenerBlock,
        /yuiGuideInterpageResources\.addEventListener\(\s*window,\s*['"]neko:tutorial-overlay-relay['"],\s*handleYuiGuideRelayedCustomEvent\s*\)/
    );
    assert.match(
        relayListenerBlock,
        /yuiGuideInterpageResources\.addEventListener\(\s*window,\s*['"]message['"],\s*handleYuiGuideRelayedWindowMessage\s*\)/
    );
    assert.doesNotMatch(relayListenerBlock, /window\.addEventListener\(/);
    assert.match(cursorRelayListenerBlock, /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]message['"]/);
    assert.doesNotMatch(cursorRelayListenerBlock, /window\.addEventListener\(['"]message['"]/);
    assert.match(storageBridgeBlock, /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]storage['"],\s*handleIcebreakerStorageBridgeEvent\)/);
    assert.doesNotMatch(storageBridgeBlock, /handleYuiGuideChatBridgeStorageEvent/);
    assert.match(clearSpotlightBlock, /yuiGuideChatSpotlightResources\.clearInterval\(yuiGuideChatSpotlightTimer\)/);
    assert.match(clearSpotlightBlock, /yuiGuideChatSpotlightResources\.destroy\(\)/);
    assert.match(clearSpotlightBlock, /yuiGuideChatSpotlightResources = createAppInterpageScopedResources\(\);/);
    assert.match(spotlightRetryBlock, /yuiGuideChatSpotlightResources\.setTimeout\(/);
    assert.doesNotMatch(spotlightRetryBlock, /window\.setTimeout\(/);
    assert.match(spotlightTrackingBlock, /yuiGuideChatSpotlightTimer = yuiGuideChatSpotlightResources\.setInterval\(/);
    assert.match(spotlightTrackingBlock, /updateYuiGuideChatSpotlight\(yuiGuideChatSpotlightKind,\s*yuiGuideChatSpotlightPcOverlayRunId\)/);
    assert.doesNotMatch(spotlightTrackingBlock, /yuiGuideChatSpotlightTimer = window\.setInterval\(/);
    assert.match(spotlightApplyBlock, /ensureYuiGuideChatSpotlightTracking\(pcOverlayRunId\)/);
    assert.doesNotMatch(preserveSpotlightBlock, /yuiGuideChatSpotlightKind = normalizedKind;\s*clearYuiGuideChatSpotlightTracking\(\);/);
    assert.match(preserveSpotlightBlock, /preserveYuiGuideChatSpotlightDuringResistance\(normalizedKind, pcOverlayRunId\)/);
    assert.match(preserveSpotlightBlock, /scheduleYuiGuideChatInputSpotlightRetry\(normalizedKind, pcOverlayRunId\)/);
    assert.match(preserveSpotlightBlock, /ensureYuiGuideChatSpotlightTracking\(pcOverlayRunId\)/);
    assert.match(pagehideCleanupBlock, /clearYuiGuideChatFlushTimer\(\)/);
    assert.match(pagehideCleanupBlock, /clearIcebreakerBridgeFlushTimer\(\)/);
    assert.match(pagehideCleanupBlock, /stopIdleChatCompactSurfaceHeartbeat\(\)/);
    assert.match(pagehideCleanupBlock, /clearYuiGuideChatSpotlightTracking\(\)/);
    assert.match(pagehideCleanupBlock, /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]pagehide['"],\s*cleanupAppInterpageTransientResources\)/);
    assert.match(scopedListenerBlock, /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]chat-avatar-preview-updated['"]/);
    assert.match(scopedListenerBlock, /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:idle-chat-minimized-state['"]/);
    assert.match(scopedListenerBlock, /yuiGuideInterpageResources\.addEventListener\(window,\s*['"]neko:compact-surface-layout-change['"]/);
    assert.doesNotMatch(scopedListenerBlock, /window\.addEventListener\(/);
    assert.match(source, /function postIcebreakerChoiceSelected\(payload\) \{\s*postIcebreakerBridgeEvent\(['"]icebreaker_choice_selected['"]/);
    assert.match(source, /function postIcebreakerFreeTextSubmitted\(payload\) \{\s*postIcebreakerBridgeEvent\(['"]icebreaker_free_text_submitted['"]/);
    assert.doesNotMatch(source, /window\.addEventListener\(['"]neko:icebreaker-choice-selected['"]/);
    assert.doesNotMatch(source, /window\.addEventListener\(['"]neko:icebreaker-free-text-submitted['"]/);
});

test('full tutorial pages load common helpers before the director', () => {
    for (const templatePath of [
        'templates/index.html',
        'templates/api_key_settings.html',
        'templates/memory_browser.html'
    ]) {
        const source = fs.readFileSync(path.join(repoRoot, templatePath), 'utf8');
        const guideHelpersIndex = source.indexOf('/static/tutorial/core/guide-helpers.js');
        const scopedResourcesIndex = source.indexOf('/static/tutorial/core/scoped-resources.js');
        const bridgeCommandBusIndex = source.indexOf('/static/tutorial/core/bridge-command-bus.js');
        const targetRegistryIndex = source.indexOf('/static/tutorial/core/target-geometry-registry.js');
        const chatAdapterIndex = source.indexOf('/static/tutorial/core/chat-window-adapter.js');
        const commonIndex = source.indexOf('/static/tutorial/yui-guide/common.js');
        const directorIndex = source.indexOf('/static/tutorial/yui-guide/director/bootstrap.js');

        assert.notEqual(guideHelpersIndex, -1, templatePath + ' should load tutorial/core/guide-helpers.js');
        assert.notEqual(scopedResourcesIndex, -1, templatePath + ' should load tutorial/core/scoped-resources.js');
        assert.notEqual(bridgeCommandBusIndex, -1, templatePath + ' should load tutorial/core/bridge-command-bus.js');
        assert.notEqual(targetRegistryIndex, -1, templatePath + ' should load tutorial/core/target-geometry-registry.js');
        assert.notEqual(chatAdapterIndex, -1, templatePath + ' should load tutorial/core/chat-window-adapter.js');
        assert.notEqual(commonIndex, -1, templatePath + ' should load tutorial/yui-guide/common.js');
        assert.ok(hasOrderedDirectorScripts(source), templatePath + ' should load all director parts in dependency order');
        assert.notEqual(directorIndex, -1, templatePath + ' should load tutorial/yui-guide/director parts');
        assert.ok(guideHelpersIndex < commonIndex, templatePath + ' should load guide helpers before common helpers');
        assert.ok(scopedResourcesIndex < commonIndex, templatePath + ' should load scoped resources before common helpers');
        assert.ok(bridgeCommandBusIndex < commonIndex, templatePath + ' should load bridge command bus before common helpers');
        assert.ok(targetRegistryIndex < commonIndex, templatePath + ' should load target registry before common helpers');
        assert.ok(chatAdapterIndex < commonIndex, templatePath + ' should load chat adapter before common helpers');
        assert.ok(commonIndex < directorIndex, templatePath + ' should load common helpers before director');
    }
});

test('lifecycle state store module is loaded before runtime and manager scripts', () => {
    const lifecyclePath = path.join(__dirname, 'tutorial/core/lifecycle-state-store.js');
    assert.ok(fs.existsSync(lifecyclePath), 'tutorial/core/lifecycle-state-store.js should exist');
    const source = fs.readFileSync(lifecyclePath, 'utf8');
    const stores = require('./tutorial/core/lifecycle-state-store.js');

    for (const exportName of ['TutorialLifecycleStateStore']) {
        assert.equal(typeof stores[exportName], 'function', exportName + ' should be exported');
        assert.match(source, new RegExp('class ' + exportName));
    }
    assert.match(source, /root\.TutorialLifecycleStores = api/);

    const orderedScripts = [
        ['templates/index.html', '/static/tutorial/core/home-tutorial-runtime.js'],
        ['templates/index.html', '/static/tutorial/core/universal-manager.js'],
        ['templates/index.html', '/static/tutorial/avatar/floating-guide-reset.js'],
        ['templates/index.html', '/static/tutorial/icebreaker/new-user-icebreaker.js'],
        ['templates/api_key_settings.html', '/static/tutorial/core/universal-manager.js'],
        ['templates/memory_browser.html', '/static/tutorial/core/universal-manager.js']
    ];

    for (const [templatePath, consumerScript] of orderedScripts) {
        const templateSource = fs.readFileSync(path.join(repoRoot, templatePath), 'utf8');
        const lifecycleIndex = templateSource.indexOf('/static/tutorial/core/lifecycle-state-store.js');
        const consumerIndex = templateSource.indexOf(consumerScript);

        assert.notEqual(lifecycleIndex, -1, templatePath + ' should load tutorial/core/lifecycle-state-store.js');
        assert.notEqual(consumerIndex, -1, templatePath + ' should load ' + consumerScript);
        assert.ok(lifecycleIndex < consumerIndex, templatePath + ' should load lifecycle stores before ' + consumerScript);
    }
});

test('seven-day tutorial state loads before every runtime consumer', () => {
    const orderedScripts = [
        ['templates/index.html', '/static/tutorial/core/avatar-floating-boot-predictor.js'],
        ['templates/index.html', '/static/tutorial/core/home-tutorial-runtime.js'],
        ['templates/index.html', '/static/tutorial/core/universal-manager.js'],
        ['templates/api_key_settings.html', '/static/tutorial/core/universal-manager.js'],
        ['templates/memory_browser.html', '/static/tutorial/core/universal-manager.js'],
        ['templates/memory_browser.html', '/static/tutorial/avatar/floating-guide-reset.js']
    ];

    for (const [templatePath, consumerScript] of orderedScripts) {
        const templateSource = fs.readFileSync(path.join(repoRoot, templatePath), 'utf8');
        const stateIndex = templateSource.indexOf('/static/tutorial/core/seven-day-state.js');
        const consumerIndex = templateSource.indexOf(consumerScript);

        assert.notEqual(stateIndex, -1, templatePath + ' should load seven-day tutorial state');
        assert.notEqual(consumerIndex, -1, templatePath + ' should load ' + consumerScript);
        assert.ok(stateIndex < consumerIndex, templatePath + ' should load seven-day state before ' + consumerScript);
    }
});

test('resistance controller support module is loaded before the director', () => {
    const controllerPath = path.join(__dirname, 'tutorial/visual/resistance-controllers.js');
    assert.ok(fs.existsSync(controllerPath), 'tutorial/visual/resistance-controllers.js should exist');
    const source = fs.readFileSync(controllerPath, 'utf8');
    const controllers = loadResistanceControllers();

    for (const exportName of [
        'ResetInterruptController',
        'SidebarPauseController',
        'PauseCoordinator',
        'TutorialTerminationRouter'
    ]) {
        assert.equal(typeof controllers[exportName], 'function', exportName + ' should be exported');
        assert.match(source, new RegExp('class ' + exportName));
    }
    assert.match(source, /root\.TutorialResistanceControllers = api/);

    for (const templatePath of [
        'templates/index.html',
        'templates/api_key_settings.html',
        'templates/memory_browser.html'
    ]) {
        const templateSource = fs.readFileSync(path.join(repoRoot, templatePath), 'utf8');
        const coreIndex = templateSource.indexOf('/static/dist/app-shell/neko-guide-core.iife.js');
        const controllerIndex = templateSource.indexOf('/static/tutorial/visual/resistance-controllers.js');
        assert.ok(coreIndex !== -1 && coreIndex < controllerIndex, templatePath + ' needs the shared guide before resistance');
        const directorIndex = templateSource.indexOf('/static/tutorial/yui-guide/director/bootstrap.js');

        assert.notEqual(controllerIndex, -1, templatePath + ' should load tutorial/visual/resistance-controllers.js');
        assert.notEqual(directorIndex, -1, templatePath + ' should load tutorial/yui-guide/director parts');
        assert.ok(controllerIndex < directorIndex, templatePath + ' should load resistance controllers before director');
    }
});

test('interpage consumes common tutorial geometry before chat bridge scripts run', () => {
    const indexTemplate = expandInitDomains(fs.readFileSync(path.join(repoRoot, 'templates', 'index.html'), 'utf8'));
    const chatTemplate = expandInitDomains(fs.readFileSync(path.join(repoRoot, 'templates', 'chat.html'), 'utf8'));
    const appInterpageSource = readInterpageContractSource();
    const interpageInitTag = '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="interpage"></script>';
    const petShellScript = '/static/dist/app-shell/neko-pet-shell.iife.js?v={{ static_asset_version }}';
    const chatShellScript = '/static/dist/app-shell/neko-chat-shell.iife.js?v={{ static_asset_version }}';

    assert.notEqual(indexTemplate.indexOf('/static/tutorial/core/bridge-command-bus.js'), -1);
    assert.notEqual(chatTemplate.indexOf('/static/tutorial/core/bridge-command-bus.js'), -1);
    assert.notEqual(indexTemplate.indexOf('/static/tutorial/core/target-geometry-registry.js'), -1);
    assert.notEqual(chatTemplate.indexOf('/static/tutorial/core/target-geometry-registry.js'), -1);
    assert.notEqual(indexTemplate.indexOf('/static/tutorial/core/chat-window-adapter.js'), -1);
    assert.notEqual(chatTemplate.indexOf('/static/tutorial/core/chat-window-adapter.js'), -1);
    assert.notEqual(indexTemplate.indexOf('/static/tutorial/core/command-registry.js'), -1);
    assert.notEqual(chatTemplate.indexOf('/static/tutorial/core/command-registry.js'), -1);
    assert.notEqual(indexTemplate.indexOf('/static/tutorial/core/script-normalizer.js'), -1);
    assert.notEqual(chatTemplate.indexOf('/static/tutorial/core/script-normalizer.js'), -1);
    assert.notEqual(indexTemplate.indexOf('/static/tutorial/core/timeline-engine.js'), -1);
    assert.notEqual(chatTemplate.indexOf('/static/tutorial/core/timeline-engine.js'), -1);
    assert.notEqual(indexTemplate.indexOf('/static/tutorial/core/visual-runtime.js'), -1);
    assert.notEqual(chatTemplate.indexOf('/static/tutorial/core/visual-runtime.js'), -1);

    assert.equal(indexTemplate.indexOf('/static/app/app-interpage/'), -1, 'index.html must not reference legacy app-interpage scripts');
    assert.equal(chatTemplate.indexOf('/static/app/app-interpage/'), -1, 'chat.html must not reference legacy app-interpage scripts');
    assert.ok(indexTemplate.includes(petShellScript), 'index.html should load neko-pet-shell.iife.js');
    assert.ok(chatTemplate.includes(chatShellScript), 'chat.html should load neko-chat-shell.iife.js');
    assert.ok(indexTemplate.includes(interpageInitTag), 'index.html should activate interpage via init.js');
    assert.ok(chatTemplate.includes(interpageInitTag), 'chat.html should activate interpage via init.js');
    assert.ok(
        indexTemplate.indexOf(petShellScript) < indexTemplate.indexOf(interpageInitTag),
        'index.html should load neko-pet-shell.iife.js before init.js[data-init-domain="interpage"]'
    );
    assert.ok(
        chatTemplate.indexOf(chatShellScript) < chatTemplate.indexOf(interpageInitTag),
        'chat.html should load neko-chat-shell.iife.js before init.js[data-init-domain="interpage"]'
    );
    assert.ok(
        indexTemplate.indexOf('data-init-domain="cross-window-bus"') >= 0
            && indexTemplate.indexOf('data-init-domain="cross-window-bus"') < indexTemplate.indexOf(interpageInitTag)
            && indexTemplate.indexOf('data-init-domain="app-state"') >= 0
            && indexTemplate.indexOf('data-init-domain="app-state"') < indexTemplate.indexOf(interpageInitTag)
            && indexTemplate.indexOf('/static/tutorial/core/guide-helpers.js') >= 0
            && indexTemplate.indexOf('/static/tutorial/core/guide-helpers.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/scoped-resources.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/bridge-command-bus.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/target-geometry-registry.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/chat-window-adapter.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/command-registry.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/script-normalizer.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/timeline-engine.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/core/visual-runtime.js') < indexTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && indexTemplate.indexOf('/static/tutorial/yui-guide/common.js') < indexTemplate.indexOf(interpageInitTag),
        'index.html should load cross-window-bus, app-state, scoped resources, and common helpers before interpage init.js'
    );
    assert.ok(
        chatTemplate.indexOf('data-init-domain="cross-window-bus"') >= 0
            && chatTemplate.indexOf('data-init-domain="cross-window-bus"') < chatTemplate.indexOf(interpageInitTag)
            && chatTemplate.indexOf('data-init-domain="app-state"') >= 0
            && chatTemplate.indexOf('data-init-domain="app-state"') < chatTemplate.indexOf(interpageInitTag)
            && chatTemplate.indexOf('/static/tutorial/core/guide-helpers.js') >= 0
            && chatTemplate.indexOf('/static/tutorial/core/guide-helpers.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/scoped-resources.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/bridge-command-bus.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/target-geometry-registry.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/chat-window-adapter.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/command-registry.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/script-normalizer.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/timeline-engine.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/core/visual-runtime.js') < chatTemplate.indexOf('/static/tutorial/yui-guide/common.js')
            && chatTemplate.indexOf('/static/tutorial/yui-guide/common.js') < chatTemplate.indexOf(interpageInitTag),
        'chat.html should load cross-window-bus, app-state, scoped resources, and common helpers before interpage init.js'
    );
    assert.match(appInterpageSource, /createYuiGuideTargetGeometryRegistry\(\)/);
    assert.match(appInterpageSource, /function getYuiGuideChatSpotlightElementWithCreateFlag\(createIfMissing\) \{[\s\S]*document\.createElement\(['"]div['"]\)[\s\S]*spotlight\.id = ['"]yui-guide-chat-spotlight['"]/);
    assert.match(appInterpageSource, /getYuiGuideChatTargetRegistryEntryByExternalKind\(kind\)/);
    assert.match(appInterpageSource, /entry\.localSelectors\.some\(function\s*\(selector\)/);
    assert.match(appInterpageSource, /getYuiGuideChatTargetShape\(kind\)/);
    assert.match(appInterpageSource, /getYuiGuideChatTargetShape\(kind\) === ['"]circle['"]/);
    const shouldAlignFunctionStart = appInterpageSource.indexOf(
        'function shouldAlignYuiGuideChatSpotlightToCapsuleText(kind, variant, metrics)'
    );
    const sourceRectFunctionStart = appInterpageSource.indexOf(
        'function getYuiGuideChatSpotlightSourceRect(kind, variant, rect, metrics)'
    );
    assert.notEqual(shouldAlignFunctionStart, -1);
    assert.notEqual(sourceRectFunctionStart, -1);
    const shouldAlignFunction = getBalancedBlockFrom(appInterpageSource, shouldAlignFunctionStart);
    const sourceRectFunction = getBalancedBlockFrom(appInterpageSource, sourceRectFunctionStart);
    // 修改原因：Niri 的 capsuleBody 使用已提交布局坐标，不再叠加文字起点平移；
    // 标准 Wayland 和普通 input + plain-capsule 保留既有视觉契约。
    assert.match(shouldAlignFunction, /metrics\.waylandWorkAreaCarrier === true/);
    assert.match(shouldAlignFunction, /metrics\.niriWaylandRuntime !== true/);
    assert.match(sourceRectFunction, /anchorOffsetX \* YUI_GUIDE_CHAT_CAPSULE_TEXT_ALIGNMENT_RATIO/);
    assert.match(sourceRectFunction, /width:\s*rect\.width/);
    assert.doesNotMatch(sourceRectFunction, /sourceRect\.width = Math\.max\(1, rect\.left \+ rect\.width - sourceRect\.left\)/);
    assert.match(sourceRectFunction, /return \{ rect: sourceRect \};/);
});

test('daily guide files consume common helpers instead of redeclaring shared helpers', () => {
    for (const fileName of dayGuideFiles) {
        const source = fs.readFileSync(path.join(repoRoot, 'static', fileName), 'utf8');

        assert.match(source, /window\.YuiGuideCommon/);
        assert.doesNotMatch(source, /function deepFreeze\(value\)/);
        assert.doesNotMatch(source, /function registerGuide\(config\)/);
        assert.doesNotMatch(source, /function zhAudio\(fileName\)/);
        assert.doesNotMatch(source, /function audioFilesForAllLocales\(fileName\)/);
    }
});

test('plugin handoff resolves all five retained clips across direct and fallback locales', async () => {
    const requests = [];
    class MetadataAudio {
        load() {
            if (!this.onloadedmetadata) return;
            requests.push(this.src);
            this.duration = 1;
            this.onloadedmetadata();
        }
        pause() {}
        removeAttribute() {}
    }
    const context = vm.createContext({ Audio: MetadataAudio, window: { setTimeout, clearTimeout } });
    const { createGuideAudio } = runMigratedPartInContext('frontend/plugin-manager/src/yui-guide/audio.ts', context);
    const clips = {
        takeover_plugin_preview_dashboard: '有了它们，我不光能看.mp3',
        interrupt_resist_light_1: '喵！现在是人家的教学.mp3',
        interrupt_resist_light_2: '真是的，又在乱动鼠标.mp3',
        interrupt_resist_light_3: '最后警告一次喵！你要.mp3',
        interrupt_angry_exit: '人家已经忍你很久了！.mp3'
    };
    const locales = {
        'zh-CN': 'zh', 'zh-TW': 'zh', en: 'en', es: 'en', pt: 'en', ja: 'ja', ko: 'ko', ru: 'ru'
    };
    for (const [locale, recorded] of Object.entries(locales)) {
        const audio = createGuideAudio(() => locale);
        for (const [voiceKey, file] of Object.entries(clips)) {
            const duration = await audio.resolveNarrationDurationMs({ voiceKey });
            assert.equal(duration, 1000, `${locale}:${voiceKey}`);
            assert.equal(requests.shift(), `/static/assets/tutorial/guide-audio/${recorded}/${encodeURIComponent(file)}`);
            const stat = fs.statSync(path.join(__dirname, 'assets/tutorial/guide-audio', recorded, file));
            assert.ok(stat.isFile() && stat.size > 0, `${recorded}:${file}`);
        }
    }
});

test('director delegates external chat bridge messages to the command bus', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const constructorBlock = source.split('    class YuiGuideDirector {')[1].split(
        '            const capabilityApi = window.homeTutorialPlatformCapabilities;',
        1
    )[0];
    const postBlock = source.split('        postExternalChatGuideMessage(message) {')[1].split(
        '        getSceneSpotlightTarget',
        1
    )[0];

    assert.match(constructorBlock, /this\.chatBridgeCommandBus = createYuiGuideChatBridgeCommandBus/);
    assert.match(constructorBlock, /nativeRelayProvider:\s*\(\) => window\.nekoTutorialOverlay \|\| null/);
    assert.match(postBlock, /this\.chatBridgeCommandBus\.post\(outgoingMessage\)/);
    assert.doesNotMatch(postBlock, /nekoBroadcastChannel/);
    assert.doesNotMatch(postBlock, /relayToChat/);
});

test('director streams guide chat text over voice duration without an empty placeholder', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const appendBlock = source.split('        appendGuideChatMessage(text, options) {')[1].split(
        '        focusAndHighlightChatInput',
        1
    )[0];
    const streamBlock = source.split('        streamGuideChatMessage(message, content, options) {')[1].split(
        '        appendGuideChatMessage(text, options) {',
        1
    )[0];
    const resolveDurationBlock = source.split('        resolveGuideChatStreamDurationMs(content, options) {')[1].split(
        '        streamGuideChatMessage(message, content, options) {',
        1
    )[0];

    assert.match(appendBlock, /const initialVisibleText = Array\.from\(content\)\.slice\(0,\s*1\)\.join\(''\)/);
    assert.match(appendBlock, /initialVisibleTextLength:\s*Array\.from\(initialVisibleText\)\.length/);
    assert.match(appendBlock, /cloneGuideChatMessageWithText\(message,\s*initialVisibleText,\s*'streaming'\)/);
    assert.doesNotMatch(appendBlock, /cloneGuideChatMessageWithText\(message,\s*content,\s*'streaming'\)/);
    assert.doesNotMatch(appendBlock, /cloneGuideChatMessageWithText\(message,\s*'',\s*'streaming'\)/);
    assert.match(streamBlock, /initialVisibleTextLength/);
    assert.match(streamBlock, /elapsedActiveMs \/ durationMs/);
    assert.doesNotMatch(streamBlock, /revealTextImmediately/);
    assert.match(resolveDurationBlock, /if \(voiceDurationMs > 0\) \{\s*return voiceDurationMs;\s*\}/);
    assert.doesNotMatch(resolveDurationBlock, /resolveGuideChatStreamSyncDurationMs/);
});

test('interaction takeover delegates external chat commands to the command bus boundary', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/interaction-takeover.js'), 'utf8');
    const constructorBlock = source.split('        constructor(options) {')[1].split(
        '        setActive(active) {',
        1
    )[0];
    const commandsBlock = source.split('        setExternalizedChatButtonsDisabled(disabled) {')[1].split(
        '        clearExternalizedChatFx() {',
        1
    )[0];

    assert.match(constructorBlock, /this\.externalChatCommandBus = this\.createExternalChatCommandBus\(\);/);
    assert.doesNotMatch(constructorBlock, /addEventListener\((?:'pointerdown'|'click')/);
    assert.doesNotMatch(source, /interactionGuardHandler/);
    assert.doesNotMatch(source, /onInteractionGuard/);
    assert.match(source, /createExternalChatCommandBus\(\) \{[\s\S]*this\.window\.YuiGuideCommon[\s\S]*createTutorialBridgeCommandBus/);
    assert.match(source, /resolveCharacterName\(\) \{/);
    assert.doesNotMatch(source, /message\.lanlan_name = this\.resolveCharacterName\(\);/);
    assert.match(source, /postExternalChatCommand\(action,\s*payload,\s*options\) \{[\s\S]*this\.externalChatCommandBus\.post\(message,\s*normalizedOptions\)/);
    assert.match(source, /resolveCharacterName\(\) \{[\s\S]*this\.window\.appState[\s\S]*this\.window\.lanlan_config/);
    assert.match(source, /if \(!message\.lanlan_name\) \{[\s\S]*const characterName = this\.resolveCharacterName\(\);[\s\S]*message\.lanlan_name = characterName;/);
    assert.match(source, /getExternalizedChatTutorialRunId\(\) \{/);
    assert.match(source, /getItem\('yuiGuidePcOverlayRunId'\)/);
    assert.match(source, /const tutorialRunId = this\.getExternalizedChatTutorialRunId\(\);/);
    assert.match(source, /if \(tutorialRunId && !message\.tutorialRunId\) \{[\s\S]*message\.tutorialRunId = tutorialRunId;/);
    assert.match(source, /if \(tutorialRunId && !message\.pcOverlayRunId\) \{[\s\S]*message\.pcOverlayRunId = tutorialRunId;/);
    assert.match(commandsBlock, /this\.postExternalChatCommand\('yui_guide_set_chat_buttons_disabled'/);
    assert.match(commandsBlock, /this\.postExternalChatCommand\('yui_guide_set_chat_cursor'/);
    assert.match(commandsBlock, /this\.postExternalChatCommand\('yui_guide_drag_chat_cursor'/);
    assert.match(source, /clearExternalizedChatGuideMessages\(\) \{[\s\S]*this\.postExternalChatCommand\('yui_guide_clear_chat_messages'/);
    const clearFxBlock = source.split('        clearExternalizedChatFx() {')[1].split(
        '        onExternalChatReady() {',
        1
    )[0];
    assert.doesNotMatch(clearFxBlock, /clearExternalizedChatGuideMessages/);
    assert.doesNotMatch(clearFxBlock, /yui_guide_clear_chat_messages/);
    assert.doesNotMatch(commandsBlock, /getExternalChatChannel\(\)/);
    assert.doesNotMatch(commandsBlock, /channel\.postMessage/);
});

test('standalone chat guide lock uses a transparent shield instead of per-input locks', () => {
    const source = readInterpageContractSource();
    const lockBlock = sliceBetween(
        source,
        'function applyYuiGuideChatLockState(disabled) {',
        'function getReactChatWindowHost() {'
    );

    assert.match(source, /function ensureYuiGuideStandaloneInteractionShield\(\) \{/);
    assert.match(source, /function setYuiGuideStandaloneGlobalInteractionShieldEnabled\(enabled\) \{/);
    assert.match(source, /shield\.id = ['"]yui-guide-standalone-interaction-shield['"];/);
    const interaction = fs.readFileSync(path.join(repoRoot, 'frontend/shared-yui-guide/interaction.ts'), 'utf8');
    assert.match(source, /setGuideCaptureListeners\(\s*shield,\s*YUI_GUIDE_STANDALONE_INTERACTION_SHIELD_EVENTS,\s*yuiGuideStandaloneInteractionShieldBlocker,\s*true/);
    assert.match(source, /setGuideCaptureListeners\(\s*window,\s*YUI_GUIDE_STANDALONE_INTERACTION_SHIELD_EVENTS,\s*yuiGuideStandaloneInteractionShieldBlocker,\s*shouldEnable/);
    assert.match(interaction, /target\.addEventListener\(type,\s*listener,\s*options\)/);
    assert.match(interaction, /target\.removeEventListener\(type,\s*listener,\s*true\)/);
    assert.match(source, /function isYuiGuideStandaloneMovementEvent\(event\) \{/);
    assert.match(source, /event\.type === ['"]pointermove['"]/);
    assert.match(source, /event\.type === ['"]mousemove['"]/);
    assert.match(source, /event\.type === ['"]touchmove['"]/);
    assert.match(source, /if \(isYuiGuideStandaloneMovementEvent\(event\)\) \{[\s\S]*?return;/);
    assert.match(source, /blockGuideInteraction\(event\)/);
    assert.match(interaction, /event\.isTrusted === false/);
    assert.match(source, /document\.body\.classList\.add\(['"]yui-guide-standalone-input-shield-active['"]\);/);
    assert.match(lockBlock, /setYuiGuideStandaloneInteractionShieldEnabled\(locked\);/);
    assert.match(lockBlock, /document\.body\.classList\.remove\(['"]yui-guide-chat-buttons-disabled['"]\);/);
    assert.doesNotMatch(lockBlock, /readOnly\s*=/);
    assert.doesNotMatch(lockBlock, /contenteditable/);
    assert.doesNotMatch(lockBlock, /classList\.toggle\(['"]yui-guide-chat-buttons-disabled['"]/);
});

test('interaction takeover preserves external chat spotlight clears during resistance pause', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/interaction-takeover.js'), 'utf8');
    const spotlightBlock = source.split('        setExternalizedChatSpotlight(kind) {')[1].split(
        '        setExternalizedChatCursor(kind, options) {',
        1
    )[0];

    assert.match(spotlightBlock, /const previousKind = this\.externalizedChatSpotlightKind;/);
    assert.match(spotlightBlock, /const normalizedKind = typeof kind === 'string' \? kind : '';/);
    assert.match(spotlightBlock, /this\.externalizedChatSpotlightKind = normalizedKind;/);
    assert.match(spotlightBlock, /\(this\.externalizedChatSpotlightKind \|\| previousKind \|\| previousVariant\)/);
    assert.match(spotlightBlock, /safeInvoke\(this\.isResistancePaused,\s*\[\],\s*false\) === true/);
    assert.match(spotlightBlock, /message\.preserveDuringResistance = true;/);
    assert.match(spotlightBlock, /this\.postExternalChatCommand\('yui_guide_set_chat_spotlight', message\);/);
    assert.match(source, /preserveExternalizedChatSpotlightDuringResistance\(\) \{/);
    assert.match(source, /preserveDuringResistance:\s*true/);
});

test('externalized chat spotlight ownership stops home overlay spotlight tracking', () => {
    const directorSource = readDirectorSource(path.join(repoRoot, 'static'));
    const overlaySource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/overlay.js'), 'utf8');
    const sceneOrchestratorSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scene-orchestrator.js'), 'utf8');
    const visualRuntimeSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/visual-runtime.js'), 'utf8');
    const settingsTourSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/settings-tour-flow.js'), 'utf8');
    const operationRegistrySource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/operation-registry.js'), 'utf8');
    const chatAdapterSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/chat-window-adapter.js'), 'utf8');
    const clearSpotlightBlock = overlaySource.split('        clearSpotlight(options) {')[1].split(
        '        hasCursorPosition() {',
        1
    )[0];
    const helperBlock = directorSource.split('        clearHomeSpotlightsForExternalizedChat() {')[1].split(
        '        hideHomeCursorForExternalizedChat() {',
        1
    )[0];
    const setTargetBlock = directorSource.split('        setExternalizedChatGuideTarget(kind, options) {')[1].split(
        '        isDay3AvatarToolsSceneId(sceneId) {',
        1
    )[0];
    const adapterSetSpotlightBlock = chatAdapterSource.split('            setSpotlight(targetKey) {')[1].split(
        '            setCursor(targetKey, cursorOptions) {',
        1
    )[0];

    assert.match(clearSpotlightBlock, /const preservePcOverlaySpotlights = !!\(/);
    assert.match(clearSpotlightBlock, /options\.preservePcOverlaySpotlights === true/);
    assert.match(clearSpotlightBlock, /this\.stopSpotlightTracking\(\);/);
    assert.match(clearSpotlightBlock, /this\.spotlightState\.clearAll\(\);/);
    assert.match(clearSpotlightBlock, /if \(this\.isPcOverlayActive\(\) && !preservePcOverlaySpotlights\) \{/);
    assert.match(helperBlock, /this\.overlay\.clearSpotlight\(\{\s*preservePcOverlaySpotlights: true\s*\}\);/);
    assert.match(setTargetBlock, /const spotlightVariant = options && typeof options\.spotlightVariant === 'string'/);
    assert.match(setTargetBlock, /this\.clearHomeSpotlightsForExternalizedChat\(\);[\s\S]*setExternalizedChatSpotlight\(normalizedKind,\s*\{[\s\S]*variant: spotlightVariant/);
    assert.match(sceneOrchestratorSource, /clearHomeSpotlightsForExternalizedChat\(\);[\s\S]*setExternalizedChatSpotlight\(\s*introExternalizedChatSpotlightKind,\s*externalizedSpotlightOptions/);
    assert.match(sceneOrchestratorSource, /clearHomeSpotlightsForExternalizedChat\(\);[\s\S]*setExternalizedChatSpotlight\(\s*externalizedSpotlightKind,\s*externalizedSpotlightOptions/);
    assert.match(visualRuntimeSource, /clearHomeSpotlightsForExternalizedChat\(\);[\s\S]*setExternalizedChatSpotlight\(\s*normalizedIntroKind,\s*externalizedSpotlightOptions/);
    assert.match(visualRuntimeSource, /clearHomeSpotlightsForExternalizedChat\(\);[\s\S]*setExternalizedChatSpotlight\(\s*externalizedSpotlightKind,\s*externalizedSpotlightOptions/);
    assert.match(settingsTourSource, /clearHomeSpotlightsForExternalizedChat\(\);[\s\S]*setExternalizedChatSpotlight\(\s*introExternalizedChatSpotlightKind,\s*\{[\s\S]*variant: spotlightVariant/);
    assert.match(operationRegistrySource, /clearHomeSpotlightsForExternalizedChat\(\);[\s\S]*setExternalizedChatSpotlight\(/);
    assert.match(chatAdapterSource, /const beforeExternalizedSpotlight = typeof normalizedOptions\.beforeExternalizedSpotlight === 'function'/);
    assert.match(chatAdapterSource, /function getExternalizedRunMeta\(\) \{/);
    assert.match(chatAdapterSource, /getExternalizedChatTutorialRunId\(\)/);
    assert.match(chatAdapterSource, /pcOverlayRunId: tutorialRunId/);
    assert.match(chatAdapterSource, /function notifyBeforeExternalizedSpotlight\(kind\) \{/);
    assert.match(chatAdapterSource, /try \{[\s\S]*beforeExternalizedSpotlight\(kind, getExternalizedRunMeta\(\)\);[\s\S]*catch \(error\) \{/);
    assert.match(adapterSetSpotlightBlock, /const externalKind = getExternalKind\(targetKey\);/);
    assert.match(adapterSetSpotlightBlock, /notifyBeforeExternalizedSpotlight\(externalKind\);/);
    assert.match(adapterSetSpotlightBlock, /setExternalizedChatSpotlight\(externalKind\)/);
    assert.match(directorSource, /beforeExternalizedSpotlight: \(\) => this\.clearHomeSpotlightsForExternalizedChat\(\)/);
});

test('new user icebreaker consumes and locks choice prompt while advancing branches', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/icebreaker/new-user-icebreaker.js'), 'utf8');
    const advanceWithChoiceStart = source.indexOf('    function advanceWithChoice(session, option, choice, label, choiceNodeId) {');
    assert.notEqual(advanceWithChoiceStart, -1, 'expected advanceWithChoice definition');
    const advanceWithChoiceBlock = getBalancedBlockFrom(source, advanceWithChoiceStart);
    const handleChoiceStart = source.indexOf('    function handleChoice(detail) {');
    assert.notEqual(handleChoiceStart, -1, 'expected handleChoice definition');
    const handleChoiceBlock = getBalancedBlockFrom(source, handleChoiceStart);

    assert.match(handleChoiceBlock, /if \(session\.choiceInFlight \|\| session\.freeTextInFlight\) return;/);
    assert.match(handleChoiceBlock, /session\.choiceInFlight = true;\s*consumeChoicePrompt\(node, session\.localeData\);/);
    assert.ok(handleChoiceBlock.indexOf('consumeChoicePrompt(') < handleChoiceBlock.indexOf("appendChatMessage('user'"));
    assert.match(
        handleChoiceBlock,
        /appendChatMessage\('user'[\s\S]*\)\.then\(function \(message\) \{[\s\S]*return advanceWithChoice\(session,\s*option,\s*choice,\s*label,\s*choiceNodeId\);/
    );
    assert.match(advanceWithChoiceBlock, /if \(option\.next\) return deliverNode\(option\.next\);/);
    assert.match(
        handleChoiceBlock,
        /\}\)\.then\(function \(result\) \{[\s\S]*if \(activeSession === session\) \{\s*session\.choiceInFlight = false;/
    );
    assert.match(
        handleChoiceBlock,
        /\.catch\(function \(error\) \{[\s\S]*session\.choiceInFlight = false;\s*setChoicePrompt\(node,\s*session\.localeData\);/
    );
});

test('both candy questions reserve input through the next response', async () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/icebreaker/new-user-icebreaker.js'), 'utf8');
    const functions = ['setChoicePrompt', 'consumeChoicePrompt', 'clearChoicePrompt'].map(name => {
        const start = source.indexOf('    function ' + name + '(');
        assert.notEqual(start, -1, 'expected ' + name + ' definition');
        return getBalancedBlockFrom(source, start);
    });
    const events = [];
    const context = vm.createContext({
        activeSession: { sessionId: 'fixture' }, SOURCE: 'new_user_icebreaker',
        window: { __NEKO_MULTI_WINDOW__: true }, firstSeatPrompts: new WeakSet(), seatScene: null,
        shouldRenderIcebreakerOnLocalChatHost: () => false,
        buildPromptOptions: node => node.options,
        broadcastIcebreakerChoicePrompt: prompt => events.push(structuredClone(prompt)),
        broadcastIcebreakerClearChoicePrompt: sessionId => events.push({ cleared: sessionId }),
    });
    vm.runInContext(functions.join('\n'), context);
    const options = [{ choice: 'A', label: 'example' }];
    const base = { sessionId: 'fixture', gameType: 'new_user_icebreaker' };
    for (const clip of [1601, 1604, undefined]) {
        const node = { clip, options };
        const delivered = context.setChoicePrompt(node, {}, 750);
        // Bind input immediately. Only button visibility waits for revealDelayMs.
        assert.deepEqual(events.shift(), {
            ...base, options, revealDelayMs: 750, ...(clip ? { seatStage: 'question' } : {}),
            ...(clip === 1604 ? { day1SeatHint: 'hide' } : {}),
        });
        assert.equal(await delivered, true);
        context.consumeChoicePrompt(node, {});
        assert.deepEqual(events.splice(0), [clip === 1601 || clip === 1604
            ? { ...base, options: [], seatStage: 'waiting', revealDelayMs: 0 }
            : { cleared: 'fixture' }]);
    }
});

test('new user icebreaker exports state used by greeting gating', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/icebreaker/new-user-icebreaker.js'), 'utf8');

    assert.match(source, /window\.NekoNewUserIcebreakerState\s*=\s*\{/);
    assert.match(source, /readStore:\s*readStore/);
    assert.match(source, /hasCompletedDay:\s*isDayCompleted/);
    assert.match(source, /isPeriodActive:\s*isPeriodActive/);
});

test('director exposes phase one guard and timing helpers for complex sequences', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const directorSource = source.split('    class YuiGuideDirector {')[1];
    const helperBlock = directorSource.split('        isStopping() {')[1].split(
        '        setTutorialTakingOver(active) {',
        1
    )[0];
    const keyboardBlock = source.split('        async runTakeoverKeyboardControlSequence')[1].split(
        '        async runPluginDashboardLaunchSequence',
        1
    )[0];
    const launchBlock = source.split('        async runPluginDashboardLaunchSequence')[1].split(
        '        async runPluginPreviewHomeExitSequence',
        1
    )[0];
    const captureBlock = source.split('        async runTakeoverCaptureActionSequence')[1].split(
        '        async runTakeoverSettingsPeekSequence',
        1
    )[0];

    assert.match(helperBlock, /isGuardFailed\(runId\)/);
    assert.match(helperBlock, /createSceneScaler\(voiceKey\)/);
    assert.match(helperBlock, /createNarrationPromise\(scene,\s*text,\s*voiceKey,\s*options\)/);
    assert.match(helperBlock, /finalizeScene\(runId,\s*options\)/);
    assert.match(keyboardBlock, /const scaleSceneMs = this\.createSceneScaler\(performance && performance\.voiceKey\);/);
    assert.match(keyboardBlock, /const guardFailed = \(\) => this\.isGuardFailed\(runId\);/);
    assert.match(launchBlock, /const scaleSceneMs = this\.createSceneScaler\(performance && performance\.voiceKey\);/);
    assert.match(launchBlock, /const guardFailed = \(\) => this\.isGuardFailed\(runId\);/);
    assert.match(captureBlock, /const scaleSceneMs = this\.createSceneScaler\(performance && performance\.voiceKey\);/);
    assert.match(captureBlock, /const guardFailed = \(\) => this\.isGuardFailed\(runId\);/);
    assert.match(source, /this\.takeoverOriginalAgentSwitches = null;/);
    assert.match(source, /async captureDay1TakeoverAgentSwitches\(\) \{/);
    assert.match(source, /async restoreDay1TakeoverAgentSwitches\(reason\) \{/);
    assert.match(source, /setAgentFlagEnabled\('computer_use_enabled', originalKeyboardControl\)/);
    assert.match(source, /setAgentMasterEnabled\(false\)/);
    assert.match(source, /restoreDay1TakeoverAgentSwitches\('termination_cleanup'\)/);
    assert.match(source, /restoreDay1TakeoverAgentSwitches\('destroy'\)/);
});

test('director routes resistance interrupts through ResistanceController boundary', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const resistanceSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/resistance-controllers.js'), 'utf8');
    const cssSource = fs.readFileSync(path.join(repoRoot, 'static', 'css/yui-guide.css'), 'utf8');
    const pluginRuntimeSource = ['yui-guide-runtime.ts', 'yui-guide/audio.ts', 'yui-guide/session.ts', 'yui-guide/styles.ts']
        .map(name => fs.readFileSync(path.join(repoRoot, 'frontend/plugin-manager/src', name), 'utf8'))
        .join('\n');
    const sharedProtocol = fs.readFileSync(path.join(repoRoot, 'frontend/shared-yui-guide/protocol.ts'), 'utf8');
    const sharedGesture = fs.readFileSync(path.join(repoRoot, 'frontend/shared-yui-guide/gesture.ts'), 'utf8');
    const sharedNarration = fs.readFileSync(path.join(repoRoot, 'frontend/shared-yui-guide/narration.ts'), 'utf8');
    const resetSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/avatar/floating-guide-reset.js'), 'utf8');
    const voiceQueueSource = source.split('    class YuiGuideVoiceQueue {')[1].split(
        '    class YuiGuideEmotionBridge {',
        1
    )[0];
    const audioContextPlaybackBlock = voiceQueueSource.split('        async playPreviewAudioThroughContext(')[1].split(
        '        resolveGuideAudioSrc(',
        1
    )[0];
    const speakBlock = voiceQueueSource.split('        async speak(text, options) {')[1].split(
        '        capturePlaybackSnapshot() {',
        1
    )[0];
    const directorSource = source.split('    class YuiGuideDirector {')[1];
    const constructorBlock = directorSource.split(
        '            this.keydownHandler = this.onKeyDown.bind(this);',
        1
    )[0];
    const resistanceControllerSource = resistanceSource.split('    class ResistanceController {')[1] || '';
    const resistanceControllerBlock = resistanceControllerSource.split(
        '    class PauseCoordinator {',
        1
    )[0];
    const playResistanceBlock = directorSource.split('        playLightResistance(x, y, options) {')[1].split(
        '        async abortAsAngryExit(source) {',
        1
    )[0];
    const angryExitBlock = directorSource.split('        async abortAsAngryExit(source) {')[1].split(
        '        requestTermination(reason, tutorialReason) {',
        1
    )[0];
    const pointerDownBlock = directorSource.split('        onPointerDown(event) {')[1].split(
        '        handleInterrupt(event) {',
        1
    )[0];
    const handleInterruptBlock = directorSource.split('        handleInterrupt(event) {')[1].split(
        '        noteUserCursorRevealSuppressionAttempt(distance, now) {',
        1
    )[0];
    const destroyBlock = directorSource.split('        destroy() {\n            if (this.destroyed) {')[1].split(
        '        onKeyDown(event) {',
        1
    )[0];

    assert.match(resistanceSource, /class ResistanceController/);
    assert.match(resistanceSource, /RESISTANCE_VOICE_KEYS: DEFAULT_RESISTANCE_VOICE_KEYS/);
    assert.match(sharedNarration, /const RESISTANCE_VOICE_KEYS = Object\.freeze\(\[/);
    assert.match(sharedNarration, /'interrupt_resist_light_1',[\s\S]*'interrupt_resist_light_2',[\s\S]*'interrupt_resist_light_3'/);
    assert.match(source, /const ResistanceController = TutorialResistanceControllers\.ResistanceController;/);
    assert.doesNotMatch(source, /    class ResistanceController \{/);
    assert.match(constructorBlock, /this\.resistanceController = new ResistanceController\(this\);/);
    assert.doesNotMatch(constructorBlock, /this\.interruptController/);
    assert.doesNotMatch(directorSource, /createInterruptController\(\) \{/);
    assert.doesNotMatch(resistanceControllerBlock, /this\.interruptController/);
    assert.doesNotMatch(resistanceControllerBlock, /createInterruptController\(\) \{/);
    assert.doesNotMatch(resistanceControllerBlock, /window\.TutorialInterruptController/);
    assert.match(resistanceControllerBlock, /getResistanceMessage\(performance\) \{/);
    assert.match(resistanceControllerBlock, /recordPointerDown\(event\) \{/);
    assert.match(resistanceControllerBlock, /handleInterrupt\(event\) \{/);
    assert.match(resistanceControllerBlock, /playLightResistance\(x,\s*y,\s*options\) \{/);
    assert.match(resistanceControllerBlock, /abortAsAngryExit\(source\) \{/);
    assert.match(resistanceControllerBlock, /destroy\(\) \{/);
    assert.match(resistanceControllerBlock, /\|\| director\.scenePausedForResistance[\s\S]*\|\| this\.lightResistanceActive/);
    assert.doesNotMatch(resistanceControllerBlock, /shouldAllowPausedLightResistanceInterrupt/);
    assert.match(sharedGesture, /const DEFAULT_INTERRUPT_SHAKE_WINDOW_MS = 1100/);
    assert.match(sharedGesture, /const DEFAULT_INTERRUPT_SHAKE_MIN_DISTANCE = 50/);
    assert.match(sharedGesture, /const DEFAULT_INTERRUPT_SHAKE_REQUIRED_REVERSALS = 8/);
    assert.match(sharedGesture, /const DEFAULT_INTERRUPT_SHAKE_MIN_SPAN_MS = 600/);
    assert.match(sharedGesture, /const DEFAULT_INTERRUPT_SHAKE_MIN_SUSTAINED_SPEED = 1100/);
    assert.match(sharedGesture, /reversals\.slice\(1\)\.reduce\(/);
    assert.match(resistanceControllerBlock, /trackInterruptShakeMotion\(point\) \{/);
    assert.match(resistanceControllerBlock, /return trackInterruptShakeMotion\(this\.interruptShakeMotion, point,/);
    assert.match(sharedGesture, /shakeReady = isInterruptShakeReady\(motion\.reversals\)/);
    assert.doesNotMatch(resistanceControllerBlock, /isPrimaryButtonDrag/);
    assert.doesNotMatch(resistanceControllerBlock, /director\.interruptQualifyingMoveStreak \+= 1;/);
    assert.doesNotMatch(pluginRuntimeSource, /const DEFAULT_INTERRUPT_SHAKE_/);
    assert.match(pluginRuntimeSource, /return trackInterruptShakeMotion\(this\.interruptShakeMotion, point\) !== null/);
    assert.match(pluginRuntimeSource, /RESISTANCE_VOICE_KEYS[\s\S]*?from '@neko\/shared-yui-guide\/narration'/);
    assert.match(pluginRuntimeSource, /if \(this\.interruptCount >= 4\)/);
    assert.match(pluginRuntimeSource, /const audioLocale = \['zh', 'en', 'ja', 'ko', 'ru'\]\.includes\(locale\) \? locale : 'en'/);
    assert.match(source, /const fileName = hasLocaleFile \? files\[locale\] : \(files\.en \|\| ''\);/);
    assert.match(pluginRuntimeSource, /trackInterruptShakeMotion\(point:/);
    assert.match(pluginRuntimeSource, /if \(!this\.trackInterruptShakeMotion\(shakePoint\)\) \{[\s\S]*?return[\s\S]*?this\.resetInterruptShakeMotion\(\)/);
    assert.doesNotMatch(pluginRuntimeSource, /DEFAULT_INTERRUPT_ACCELERATION_STREAK/);
    assert.doesNotMatch(pluginRuntimeSource, /DEFAULT_INTERRUPT_DISTANCE/);
    assert.match(resistanceControllerBlock, /director\.interruptCount \+= 1;/);
    assert.match(resistanceControllerBlock, /director\.abortAsAngryExit\('pointer_interrupt'\);/);
    assert.match(resistanceControllerBlock, /director\.playLightResistance\(x,\s*y,\s*\{/);
    assert.match(resistanceControllerBlock, /if \(director\.resistanceCursorTimer\) \{[\s\S]*?window\.clearTimeout\(director\.resistanceCursorTimer\);[\s\S]*?director\.resistanceCursorTimer = null;/);
    assert.doesNotMatch(resistanceControllerBlock, /director\.revealRealCursorForInterruptCount\(\);/);
    assert.match(resistanceControllerBlock, /suppressCursorReveal:\s*true/);
    assert.match(resistanceControllerBlock, /forceSystemCursorReveal:\s*true/);
    assert.match(resistanceControllerBlock, /const cursorRevealAlreadyRequested = typeof director\.revealSystemCursorTemporarily === 'function';[\s\S]*?director\.revealSystemCursorTemporarily\(2000,\s*'interrupt_resist_light'\);[\s\S]*?cursorRevealAlreadyRequested:\s*cursorRevealAlreadyRequested/);
    assert.match(resistanceControllerBlock, /if \(!normalizedOptions\.suppressCursorReveal\) \{[\s\S]*?director\.suppressResistanceCursorReveal\(normalizedOptions\);/);
    assert.match(resistanceControllerBlock, /!normalizedOptions\.cursorRevealAlreadyRequested[\s\S]*?typeof director\.revealSystemCursorTemporarily === 'function'[\s\S]*?director\.revealSystemCursorTemporarily\(2000,\s*'interrupt_resist_light'\)/);
    assert.match(resistanceControllerBlock, /this\.lightResistanceActive = true;/);
    assert.match(resistanceControllerBlock, /director\.revealSystemCursorTemporarily\(2000,\s*'interrupt_resist_light'\);/);
    assert.doesNotMatch(resistanceControllerBlock, /normalizedOptions\.forceSystemCursorReveal[\s\S]*?director\.revealSystemCursorTemporarily/);
    assert.match(directorSource, /revealSystemCursorTemporarily\(durationMs = 2000,\s*reason = 'tutorial-temporary-reveal'\)/);
    assert.match(voiceQueueSource, /this\.stopGeneration = 0;/);
    assert.match(voiceQueueSource, /stop\(\) \{[\s\S]*?this\.stopGeneration \+= 1;/);
    assert.match(speakBlock, /const stopGenerationAtStart = this\.stopGeneration;[\s\S]*?await wait\(48\);[\s\S]*?if \(this\.stopGeneration !== stopGenerationAtStart\) \{[\s\S]*?return;/);
    assert.match(speakBlock, /catch \(error\) \{[\s\S]*?AudioContext 教程语音播放失败[\s\S]*?\}[\s\S]*?if \(this\.stopGeneration !== stopGenerationAtStart\) \{[\s\S]*?return;/);
    assert.match(audioContextPlaybackBlock, /const stopGenerationAtStart = this\.stopGeneration;[\s\S]*?decodeGuideAudioBuffer[\s\S]*?if \(this\.stopGeneration !== stopGenerationAtStart\) \{[\s\S]*?return true;/);
    assert.match(directorSource, /classList\.add\('yui-user-cursor-revealed',\s*'yui-resistance-cursor-reveal'\)/);
    assert.match(directorSource, /syncPcSystemCursorTemporaryReveal\(normalizedDurationMs,\s*reason,\s*\{/);
    assert.match(directorSource, /window\.setTimeout\(\(\) => \{[\s\S]*?this\.suppressResistanceCursorReveal\(\);[\s\S]*?\},\s*normalizedDurationMs\)/);
    assert.match(directorSource, /notifyPluginDashboardSystemCursorTemporaryReveal\(durationMs,\s*reason\) \{/);
    assert.match(directorSource, /type: PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT/);
    assert.match(directorSource, /dispatchDesktopPluginDashboardSystemCursorTemporaryReveal\(payload\);/);
    assert.match(directorSource, /new CustomEvent\(DESKTOP_PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT/);
    assert.match(directorSource, /handlePluginDashboardInterruptRequest[\s\S]*?this\.notifyPluginDashboardSystemCursorTemporaryReveal\(2000,\s*'interrupt_resist_light'\);[\s\S]*?await this\.playLightResistance\(x,\s*y,\s*\{[\s\S]*?suppressCursorReveal: true,[\s\S]*?forceSystemCursorReveal: true/);
    assert.match(directorSource, /handlePluginDashboardInterruptRequest[\s\S]*?await this\.playLightResistance\(x,\s*y,\s*\{[\s\S]*?suppressCursorReveal: true,[\s\S]*?forceSystemCursorReveal: true/);
    assert.match(sharedProtocol, /PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: 'neko:yui-guide:plugin-dashboard:system-cursor-temporary-reveal'/);
    assert.match(pluginRuntimeSource, /PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT/);
    assert.match(sharedProtocol, /DESKTOP_PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: 'neko:yui-guide:desktop-system-cursor-temporary-reveal'/);
    assert.match(pluginRuntimeSource, /DESKTOP_PLUGIN_DASHBOARD_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT: DESKTOP_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT/);
    assert.match(pluginRuntimeSource, /revealSystemCursorTemporarily\(durationMs = 2000\) \{/);
    assert.match(pluginRuntimeSource, /html\.yui-guide-plugin-dashboard-running\.yui-taking-over\.yui-resistance-cursor-reveal/);
    assert.match(pluginRuntimeSource, /handleSystemCursorTemporaryRevealData\(data: unknown\) \{/);
    assert.match(pluginRuntimeSource, /if \(!sessionId \|\| !this\.isCurrentRun\(sessionId\)\) \{/);
    assert.match(pluginRuntimeSource, /handleDesktopSystemCursorTemporaryRevealEvent\(event: Event\) \{/);
    assert.match(pluginRuntimeSource, /data\.type === SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT[\s\S]*?runtime\.handleSystemCursorTemporaryRevealData\(data\)/);
    assert.match(pluginRuntimeSource, /window\.addEventListener\(DESKTOP_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT,\s*handleDesktopSystemCursorTemporaryRevealEvent,\s*true\)/);
    assert.match(pluginRuntimeSource, /window\.removeEventListener\(DESKTOP_SYSTEM_CURSOR_TEMPORARY_REVEAL_EVENT,\s*handleDesktopSystemCursorTemporaryRevealEvent,\s*true\)/);
    assert.match(pluginRuntimeSource, /window\.addEventListener\('pagehide',\s*handleRuntimePageHide,\s*true\)/);
    assert.match(pluginRuntimeSource, /window\.removeEventListener\('pagehide',\s*handleRuntimePageHide,\s*true\)/);
    assert.doesNotMatch(pluginRuntimeSource, /const originalRuntimeCleanup = runtime\.cleanup\.bind\(runtime\)/);
    assert.match(cssSource, /body\.yui-taking-over\.yui-user-cursor-revealed/);
    assert.match(cssSource, /body\.yui-taking-over\.yui-user-cursor-revealed #live2d-canvas/);
    assert.match(cssSource, /body\.yui-taking-over\.yui-resistance-cursor-reveal #react-chat-window-drag-handle/);
    assert.match(cssSource, /cursor:\s*auto !important/);
    assert.match(resistanceControllerBlock, /director\.pauseCurrentSceneForResistance\(\);/);
    assert.match(resistanceControllerBlock, /director\.interruptNarrationForResistance\(\);/);
    assert.match(resistanceControllerBlock, /director\.runInterruptResistPerformance\(\{/);
    assert.match(resistanceControllerBlock, /director\.runAngryExitPerformance\(\{/);
    assert.match(resistanceControllerBlock, /const angryExitNarrationDurationMs = director\.getGuideVoiceDurationMs\(/);
    assert.match(resistanceControllerBlock, /minDurationMs:\s*Number\.isFinite\(angryExitNarrationDurationMs\)/);
    assert.match(resistanceControllerBlock, /this\.syncSystemCursorHidden\(false,\s*'interrupt_angry_exit'\);/);
    assert.match(resistanceControllerBlock, /director\.requestTermination\(source \|\| 'angry_exit', 'angry_exit'\);/);
    assert.match(pointerDownBlock, /this\.resistanceController\.recordPointerDown\(event\);/);
    assert.match(handleInterruptBlock, /return this\.resistanceController\.handleInterrupt\(event\);/);
    assert.doesNotMatch(handleInterruptBlock, /DEFAULT_INTERRUPT_DISTANCE/);
    assert.doesNotMatch(handleInterruptBlock, /this\.interruptQualifyingMoveStreak \+= 1/);
    assert.doesNotMatch(handleInterruptBlock, /this\.interruptCount \+= 1/);
    assert.match(playResistanceBlock, /return this\.resistanceController\.playLightResistance\(x,\s*y,\s*options\);/);
    assert.match(angryExitBlock, /return this\.resistanceController\.abortAsAngryExit\(source\);/);
    assert.match(destroyBlock, /this\.resistanceController\.destroy\(\)/);
    assert.doesNotMatch(resistanceControllerBlock, /return this\.interruptController\.playLightResistance/);
    assert.doesNotMatch(resistanceControllerBlock, /return this\.interruptController\.abortAsAngryExit/);
    assert.doesNotMatch(playResistanceBlock, /this\.interruptController\.playLightResistance/);
    assert.doesNotMatch(angryExitBlock, /this\.interruptController\.abortAsAngryExit/);
    assert.doesNotMatch(destroyBlock, /this\.interruptController\.destroy\(\)/);
    assert.doesNotMatch(resetSource, /window\.TutorialResistanceControllers\.createResetInterruptController/);
    assert.doesNotMatch(resetSource, /window\.TutorialInterruptController/);
    assert.doesNotMatch(resetSource, /interruptController\.playLightResistance/);
    assert.doesNotMatch(resetSource, /interruptController\.abortAsAngryExit/);
    assert.doesNotMatch(resetSource, /createResetInterruptController/);
});

test('director wraps round-level look-at lifecycle with withLookAt helper', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const orchestratorSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scene-orchestrator.js'), 'utf8');
    const directorSource = source.split('    class YuiGuideDirector {')[1];
    const helperBlock = directorSource.split('        isStopping() {')[1].split(
        '        setTutorialTakingOver(active) {',
        1
    )[0];
    const roundBlock = source.split('        async playAvatarFloatingRound(round, options) {')[1].split(
        '        disableInterrupts() {',
        1
    )[0];

    assert.match(helperBlock, /async withLookAt\(options,\s*run\) \{/);
    assert.match(helperBlock, /this\.ensurePersistentGhostCursorLookAtPerformance\(\{/);
    assert.match(helperBlock, /this\.stopIntroVoiceCursorLookAtPerformance\(lookAtHandle,\s*completeReason\)/);
    assert.match(roundBlock, /return this\.sceneOrchestrator\.playRound\(round,\s*options\);/);
    assert.match(orchestratorSource, /return await director\.withLookAt\(\{/);
    assert.match(orchestratorSource, /completeReason: roundId \+ '_complete'/);
    assert.doesNotMatch(orchestratorSource, /let lookAtHandle = null;/);
});

test('settings tour flow owns migrated settings tour concrete scene bodies', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const settingsTourFlowSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/settings-tour-flow.js'), 'utf8');
    const day4GuideSource = fs.readFileSync(
        path.join(repoRoot, 'static', 'tutorial/yui-guide/days/day4-companion-guide.js'),
        'utf8'
    );
    const prepareSceneBlock = source.split('        async prepareAvatarFloatingScene(scene, options) {')[1].split(
        '        async runDay6PluginOpenAgentPanelFlow',
        1
    )[0];
    const resolveTargetBlock = source.split('        async resolveAvatarFloatingTarget(scene, role) {')[1].split(
        '        async resolveAvatarFloatingPersistent',
        1
    )[0];
    const inputIntroSceneBlock = source.split('        isAvatarFloatingInputIntroScene(scene) {')[1].split(
        '        getAvatarFloatingIntroSpotlightTarget(scene) {',
        1
    )[0];
    const introExternalizedKindBlock = source.split('        getAvatarFloatingIntroExternalizedSpotlightKind(scene) {')[1].split(
        '        getAvatarFloatingIntroExternalizedCursorOptions(scene) {',
        1
    )[0];
    const chatBlock = source.split('        async playDay4ChatSettingsScene')[1].split(
        '        async playDay4ModelBehaviorScene',
        1
    )[0];
    const modelBlock = source.split('        async playDay4ModelBehaviorScene')[1].split(
        '        async playDay4GazeFollowScene',
        1
    )[0];
    const gazeBlock = source.split('        async playDay4GazeFollowScene')[1].split(
        '        async playDay4PrivacyModeScene',
        1
    )[0];
    const privacyBlock = source.split('        async playDay4PrivacyModeScene')[1].split(
        '        async playDay5CharacterSettingsScene',
        1
    )[0];
    const characterSettingsBlock = source.split('        async playDay5CharacterSettingsScene')[1].split(
        '        async playDay5CharacterPanicScene',
        1
    )[0];
    const panicBlock = source.split('        async playDay5CharacterPanicScene')[1].split(
        '        async runAvatarFloatingSceneOperation',
        1
    )[0];
    const flowDay3Block = settingsTourFlowSource.split('        async playDay3PersonalizationDetailScene')[1].split(
        '        async playDay4ChatSettingsScene',
        1
    )[0];
    const flowChatBlock = settingsTourFlowSource.split('        async playDay4ChatSettingsScene')[1].split(
        '        async playDay4ModelBehaviorScene',
        1
    )[0];
    const flowModelBlock = settingsTourFlowSource.split('        async playDay4ModelBehaviorScene')[1].split(
        '        async playPanelTourScene',
        1
    )[0];
    const flowPanelTourBlock = settingsTourFlowSource.split('        async playPanelTourScene')[1].split(
        '        async playDay4GazeFollowScene',
        1
    )[0];
    const flowGazeBlock = settingsTourFlowSource.split('        async playDay4GazeFollowScene')[1].split(
        '        async playDay4PrivacyModeScene',
        1
    )[0];
    const flowPrivacyBlock = settingsTourFlowSource.split('        async playDay4PrivacyModeScene')[1].split(
        '        async playDay5CharacterSettingsScene',
        1
    )[0];
    const flowCharacterSettingsBlock = settingsTourFlowSource.split('        async playDay5CharacterSettingsScene')[1].split(
        '        async playDay5CharacterPanicScene',
        1
    )[0];
    const flowPanicBlock = settingsTourFlowSource.split('        async playDay5CharacterPanicScene')[1].split(
        '        prepareNarration(scene) {',
        1
    )[0];
    const day4ChatSettingsSceneBlock = day4GuideSource.split("id: 'day4_chat_settings'")[1].split(
        "id: 'day4_model_behavior'",
        1
    )[0];
    const day4IntroSceneBlock = day4GuideSource.split("id: 'day4_intro_companion'")[1].split(
        "id: 'day4_chat_settings'",
        1
    )[0];

    assert.match(source, /this\.settingsTourFlow = new TutorialSettingsTourFlow\.SettingsTourFlow\(this\);/);
    assert.doesNotMatch(source, /playDay2PersonalizationDetailScene/);
    assert.doesNotMatch(settingsTourFlowSource, /playDay2PersonalizationDetailScene/);
    assert.match(settingsTourFlowSource, /day3_personalization_detail:\s*'playDay3PersonalizationDetailScene'/);
    assert.match(chatBlock, /return this\.settingsTourFlow\.playDay4ChatSettingsScene\(scene,\s*\{/);
    assert.match(modelBlock, /return this\.settingsTourFlow\.playDay4ModelBehaviorScene\(scene,\s*\{/);
    assert.match(gazeBlock, /return this\.settingsTourFlow\.playDay4GazeFollowScene\(scene,\s*\{/);
    assert.match(privacyBlock, /return this\.settingsTourFlow\.playDay4PrivacyModeScene\(scene,\s*\{/);
    assert.match(characterSettingsBlock, /return this\.settingsTourFlow\.playDay5CharacterSettingsScene\(scene,\s*\{/);
    assert.match(panicBlock, /return this\.settingsTourFlow\.playDay5CharacterPanicScene\(scene,\s*\{/);
    assert.match(settingsTourFlowSource, /isSceneStale\(sceneRunId\) \{/);
    assert.match(settingsTourFlowSource, /async finalizeNarration\(sceneRunId,\s*narration,\s*context\) \{/);
    assert.match(settingsTourFlowSource, /async tourPanel\(scene,\s*sceneRunId,\s*panel,\s*narrationPromise,\s*options\) \{/);
    assert.match(settingsTourFlowSource, /getPanelTourSchema\(scene\) \{/);
    assert.match(settingsTourFlowSource, /async playPanelTourScene\(scene,\s*context,\s*schema\) \{/);
    assert.match(inputIntroSceneBlock, /sceneId === 'day4_intro_companion'/);
    assert.match(introExternalizedKindBlock, /return 'capsule-input';/);
    assert.match(day4IntroSceneBlock, /target:\s*'chat-capsule-input'/);
    assert.match(
        settingsTourFlowSource,
        /runPanelNarrationEllipse[\s\S]*director\.releaseExternalizedChatCursorToHome\(\);[\s\S]*director\.cursor\.runPauseAwareEllipse/
    );
    assert.match(
        settingsTourFlowSource,
        /const waitForEllipseYield = async \(\) => \{[\s\S]*Promise\.race\(\[narrationSettledPromise,\s*delayPromise\]\)/
    );
    assert.match(
        settingsTourFlowSource,
        /director\.cursor\.runPauseAwareEllipse[\s\S]*await waitForEllipseYield\(\);/
    );
    assert.match(
        source,
        /async moveCursorToElement\(element,\s*durationMs,\s*options\) \{[\s\S]*this\.releaseExternalizedChatCursorToHome\(\);[\s\S]*this\.cursor\.moveToRect/
    );
    assert.match(
        source,
        /async moveCursorToTrackedElement\(element,\s*durationMs,\s*options\) \{[\s\S]*this\.releaseExternalizedChatCursorToHome\(\);[\s\S]*this\.cursor\.moveToPoint/
    );
    assert.match(flowChatBlock, /return this\.playPanelTourScene\(scene,\s*context,\s*this\.getPanelTourSchema\(scene\)\);/);
    assert.match(flowModelBlock, /return this\.playPanelTourScene\(scene,\s*context,\s*this\.getPanelTourSchema\(scene\)\);/);
    assert.match(flowPanelTourBlock, /const narration = this\.prepareNarration\(scene\);/);
    assert.match(
        flowPanelTourBlock,
        /this\.createNarrationPromise\(scene,\s*narration,\s*\{[\s\S]*minDurationMs:\s*normalizedSchema\.panelMinDurationMs[\s\S]*\}\)/
    );
    assert.match(day4ChatSettingsSceneBlock, /deferSettingsSidePanelUntilCursorClick:\s*true/);
    assert.match(prepareSceneBlock, /const deferSettingsSidePanelUntilCursorClick = !!\(/);
    assert.match(
        prepareSceneBlock,
        /operation\.indexOf\('show-settings-sidepanel:'\) === 0[\s\S]*&& !deferSettingsSidePanelUntilCursorClick[\s\S]*this\.ensureAvatarFloatingSettingsSidePanel/
    );
    assert.match(
        resolveTargetBlock,
        /targetKey\.indexOf\('settings-sidepanel:'\) === 0[\s\S]*scene\.deferSettingsSidePanelUntilCursorClick === true[\s\S]*return this\.getAvatarFloatingSidePanel\(type\);[\s\S]*this\.ensureAvatarFloatingSettingsSidePanel\(type\)/
    );
    assert.match(flowPanelTourBlock, /onClickStart: \(\) => director\.openSettingsPanel\(\)/);
    assert.match(flowPanelTourBlock, /this\.tourPanel\(scene,\s*sceneRunId,\s*touredPanel,\s*narrationPromise/);
    assert.match(flowPanelTourBlock, /return this\.finalizeNarration\(sceneRunId,\s*narration,\s*normalizedContext\);/);
    for (const block of [
        flowDay3Block,
        flowGazeBlock,
        flowPrivacyBlock,
        flowCharacterSettingsBlock,
        flowPanicBlock
    ]) {
        assert.match(block, /const narration = this\.prepareNarration\(scene\);/);
        assert.match(block, /this\.createNarrationPromise\(scene,\s*narration/);
        assert.match(block, /return this\.finalizeNarration\(sceneRunId,\s*narration,\s*normalizedContext\);/);
        assert.doesNotMatch(block, /sceneRunId !== director\.sceneRunId \|\| director\.isStopping\(\)/);
        assert.doesNotMatch(block, /return this\.finalize\(sceneRunId,\s*\{/);
        assert.doesNotMatch(block, /this\.getAvatarFloatingSceneButtons\(scene\)/);
        assert.doesNotMatch(block, /this\.speakGuideLine\(text,\s*\{/);
        assert.doesNotMatch(block, /this\.armPendingGuideMessageActionTimeout\(12000\);/);
    }
});

test('Day1 activation uses the shared first-daily input cursor handoff', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const orchestratorSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scene-orchestrator.js'), 'utf8');
    const inputIntroSceneBlock = source.split('        isAvatarFloatingInputIntroScene(scene) {')[1].split(
        '        getAvatarFloatingIntroSpotlightTarget(scene) {',
        1
    )[0];
    const cursorOptionsBlock = source.split('        getAvatarFloatingIntroExternalizedCursorOptions(scene) {')[1].split(
        '        getAvatarFloatingSidePanel(type) {',
        1
    )[0];
    const cursorPreludeBlock = orchestratorSource.split('        applyFirstDailySceneIntroCursorPrelude(scene, context) {')[1].split(
        '        async resolveAndApplySceneSpotlight(scene, context) {',
        1
    )[0];

    assert.match(inputIntroSceneBlock, /sceneId === 'day1_intro_activation'/);
    assert.match(cursorOptionsBlock, /scene\.id === 'day1_intro_activation'[\s\S]*effect: this\.getExternalizedChatCursorEffect\(scene\)/);
    assert.match(cursorPreludeBlock, /getAvatarFloatingIntroExternalizedCursorOptions\(scene\)/);
});

test('director routes cursor anchor persistence through CursorAnchorStore', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const orchestratorSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scene-orchestrator.js'), 'utf8');
    const constructorBlock = source.split('    class YuiGuideDirector {')[1].split(
        '            this.keydownHandler = this.onKeyDown.bind(this);',
        1
    )[0];
    const externalAnchorBlock = source.split('        getExternalizedChatCursorAnchorPoint(maxAgeMs) {')[1].split(
        '        rememberAvatarFloatingSceneCursorAnchorFromExternalizedChat',
        1
    )[0];
    const remoteAnchorBlock = source.split('        onExternalChatCursorAnchor(event) {')[1].split(
        '        onExternalChatReady()',
        1
    )[0];
    const sceneAnchorBlock = source.split('        rememberAvatarFloatingSceneCursorAnchorPoint(sceneId, point) {')[1].split(
        '        getAvatarFloatingSceneCursorAnchor',
        1
    )[0];
    const sceneAnchorGetterBlock = source.split('        getAvatarFloatingSceneCursorAnchor(sceneIds) {')[1].split(
        '        getPreviousAvatarFloatingSceneCursorAnchor',
        1
    )[0];
    const playScenePreamble = orchestratorSource.split('        async playScene(scene, day, index, total, roundContext = {}) {')[1].split(
        '            director.clearSceneTimers();',
        1
    )[0];

    assert.match(source, /class CursorAnchorStore/);
    assert.match(constructorBlock, /this\.cursorAnchorStore = new CursorAnchorStore\(\);/);
    assert.match(externalAnchorBlock, /this\.cursorAnchorStore\.getLatestExternalizedPoint\(maxAgeMs\)/);
    assert.match(remoteAnchorBlock, /this\.cursorAnchorStore\.rememberLatestExternalizedPoint\(\{/);
    assert.match(sceneAnchorBlock, /this\.cursorAnchorStore\.rememberScenePoint\(sceneId,\s*point\)/);
    assert.match(sceneAnchorGetterBlock, /this\.cursorAnchorStore\.getScenePoint\(sceneIds\)/);
    assert.match(playScenePreamble, /director\.cursorAnchorStore\.clear\(\);/);
    assert.doesNotMatch(playScenePreamble, /avatarFloatingSceneCursorAnchorPoints = Object\.create/);
});

test('director delegates avatar floating scene operations through OperationRegistry facade', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const operationRegistrySource = fs.readFileSync(
        path.join(repoRoot, 'static', 'tutorial/core/operation-registry.js'),
        'utf8'
    );
    const constructorBlock = source.split('    class YuiGuideDirector {')[1].split(
        '            this.keydownHandler = this.onKeyDown.bind(this);',
        1
    )[0];
    const operationEntryBlock = source.split(
        '        async runAvatarFloatingSceneOperation(scene, primaryTarget, narrationStartedAt, narrationPromise, operationContext) {'
    )[1].split(
        '        closeChatToolPopover() {',
        1
    )[0];
    const operationRegistryBlock = operationRegistrySource;

    const operationRegistryApi = require('./tutorial/core/operation-registry.js');
    assert.strictEqual(typeof operationRegistryApi.OperationRegistry, 'function');
    assert.match(source, /const TutorialOperationRegistry = window\.TutorialOperationRegistry \|\| \{\};/);
    assert.match(source, /const OperationRegistry = TutorialOperationRegistry\.OperationRegistry;/);
    assert.doesNotMatch(source, /    class OperationRegistry \{/);
    assert.doesNotMatch(source, /runAvatarFloatingSceneOperationLegacy/);
    assert.match(constructorBlock, /this\.operationRegistry = new OperationRegistry\(this,\s*\{\s*registry: this\.targetGeometryRegistry,\s*pluginDashboardWindowName: PLUGIN_DASHBOARD_WINDOW_NAME,\s*resolveGuideLocale: resolveGuideLocale\s*\}\);/);
    assert.match(operationEntryBlock, /return this\.operationRegistry\.run\(scene,\s*primaryTarget,\s*narrationStartedAt,\s*narrationPromise,\s*operationContext\);/);
    assert.match(operationRegistryBlock, /class OperationRegistry/);
    assert.match(operationRegistryBlock, /resolveTargetEntry\(targetKey\) \{/);
    assert.match(operationRegistryBlock, /resolveTarget\(targetKey,\s*fallbackTarget\) \{/);
    assert.match(operationRegistryBlock, /this\.operationHandlers = \[\];/);
    assert.match(operationRegistryBlock, /registerOperation\(matcher,\s*handler\) \{/);
    assert.match(operationRegistryBlock, /registerBuiltInOperations\(\) \{/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day3-open-settings-personalization',\s*\(\) => this\.runDay3OpenSettingsPersonalization\(\)\);/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day3-settings-detail',\s*\(\) => this\.runDay3SettingsDetail\(\)\);/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day4-animation-distance-showcase'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day1-managed-scene:takeover_capture_cursor'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\(\{ prefix: 'day1-managed-scene-settled:' \},\s*\(\) => true\);/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day6-plugin-open-agent-panel-flow'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day6-plugin-open-management-panel-flow'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day6-plugin-dashboard-handoff-flow'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('day6-plugin-sidepanel-flow'/);
    assert.doesNotMatch(operationRegistryBlock, /rotate-galgame-tool-into-center/);
    assert.match(operationRegistryBlock, /this\.registerOperation\(\(context\) => \([\s\S]*context\.operation\.indexOf\('show-agent-sidepanel:'\) === 0[\s\S]*context\.scene\.activateSecondaryAction === true/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('cleanup',\s*\(context\) => this\.runCleanup\(context\.scene\)\);/);
    assert.match(operationRegistryBlock, /this\.registerOperation\(\(context\) => \([\s\S]*!context\.operation[\s\S]*context\.operation === 'show-task-hud'[\s\S]*context\.operation\.indexOf\('show-settings-sidepanel:'\) === 0/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('settings-peek-panic'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\(\{ prefix: 'show-settings-menu:' \}/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('show-settings-management'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('click'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('open-agent'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('open-screen-popup'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('open-mic-popup'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('open-compact-history-during-narration'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('open-compact-tool-fan'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('open-avatar-tool-menu'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('show-avatar-tools-then-hide-after-narration'/);
    assert.match(operationRegistryBlock, /this\.registerOperation\('toggle-avatar-tool-after-narration'/);
    assert.match(operationRegistryBlock, /async runDay3OpenSettingsPersonalization\(\) \{/);
    assert.match(operationRegistryBlock, /async runDay3SettingsDetail\(\) \{/);
    assert.match(operationRegistryBlock, /async runDay4AnimationDistanceShowcase\(scene,\s*narrationStartedAt\) \{/);
    assert.match(operationRegistryBlock, /async runDay1TakeoverCaptureCursor\(scene\) \{/);
    assert.match(operationRegistryBlock, /captureDay1TakeoverAgentSwitches/);
    assert.match(operationRegistryBlock, /async runCleanup\(scene\) \{/);
    assert.match(operationRegistryBlock, /sceneId === 'day1_takeover_return_control'/);
    assert.match(operationRegistryBlock, /sceneId === 'day1_takeover_return_control' \? 'day1-return-control' : ''/);
    assert.match(operationRegistryBlock, /const restored = await this\.director\.restoreDay1TakeoverAgentSwitches\(day1RestoreReason\);[\s\S]*return restored;/);
    assert.match(operationRegistryBlock, /async runDay6PluginOpenAgentPanelFlow\(scene\) \{/);
    assert.match(operationRegistryBlock, /async runDay6PluginOpenManagementPanelFlow\(scene\) \{/);
    assert.match(operationRegistryBlock, /async runDay6PluginDashboardHandoffFlow\(scene,\s*narrationStartedAt\) \{/);
    assert.match(operationRegistryBlock, /async runDay6PluginSidePanelFlow\(scene,\s*narrationStartedAt\) \{/);
    assert.doesNotMatch(operationRegistryBlock, /runDay3GalgameWheelDragScene/);
    assert.match(operationRegistryBlock, /async runShowAgentSidePanelAction\(scene,\s*operation\) \{/);
    assert.match(operationRegistryBlock, /async runPreparedNoopOperation\(scene,\s*operation\) \{/);
    assert.match(operationRegistryBlock, /async runSettingsPeekPanic\(scene,\s*primaryTarget,\s*narrationStartedAt\) \{/);
    assert.match(operationRegistryBlock, /async runShowSettingsMenu\(operation\) \{/);
    assert.match(operationRegistryBlock, /async runShowSettingsManagement\(scene\) \{/);
    assert.match(operationRegistryBlock, /async runClick\(primaryTarget\) \{/);
    assert.match(operationRegistryBlock, /async runOpenAgent\(scene\) \{/);
    assert.match(operationRegistryBlock, /async runOpenScreenPopup\(primaryTarget\) \{/);
    assert.match(operationRegistryBlock, /async runOpenMicPopup\(primaryTarget\) \{/);
    assert.match(operationRegistryBlock, /async runOpenCompactHistoryDuringNarration\(scene,\s*narrationStartedAt\) \{/);
    assert.match(operationRegistryBlock, /async runOpenCompactToolDrawer\(primaryTarget\) \{/);
    assert.match(operationRegistryBlock, /async runOpenAvatarToolMenu\(scene,\s*primaryTarget\) \{/);
    assert.match(operationRegistryBlock, /async runShowAvatarToolsThenHideAfterNarration\(scene,\s*primaryTarget,\s*narrationStartedAt,\s*narrationPromise\) \{/);
    assert.match(operationRegistryBlock, /async runToggleAvatarToolAfterNarration\(scene,\s*narrationStartedAt\) \{/);
    assert.match(operationRegistryBlock, /this\.resolveTarget\('chat-tool-toggle',\s*primaryTarget\)/);
    assert.match(operationRegistryBlock, /this\.resolveTarget\('chat-avatar-tools',\s*primaryTarget\)/);
    assert.match(operationRegistryBlock, /this\.resolveTarget\('chat-avatar-tools'\)/);
    assert.doesNotMatch(operationRegistryBlock, /runAvatarFloatingSceneOperationLegacy/);
    assert.match(operationRegistryBlock, /for \(let index = 0; index < this\.operationHandlers\.length; index \+= 1\) \{/);
    assert.match(operationRegistryBlock, /return true;\s*\}\s*\}\s*return \{/);
});

test('day2 Galgame guide moves straight to the drawer tool and holds the target after day swap', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const overlaySource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/overlay.js'), 'utf8');
    const day2GuideSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/days/day2-screen-voice-guide.js'), 'utf8');
    const appInterpageSource = readInterpageContractSource();
    const sceneOrchestratorSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scene-orchestrator.js'), 'utf8');
    const takeoverSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/interaction-takeover.js'), 'utf8');
    const operationRegistrySource = fs.readFileSync(
        path.join(repoRoot, 'static', 'tutorial/core/operation-registry.js'),
        'utf8'
    );
    const pcOverlayMoveBlock = overlaySource.split('        moveCursorTo(x, y, options) {')[1].split(
        '        clickCursor(durationMs) {',
        1
    )[0];
    const externalizedCursorEffectBlock = source.split('        setExternalizedChatCursorEffect(kind, effect, options) {')[1].split(
        '        clearExternalizedChatSpotlightOnly() {',
        1
    )[0];
    const clearExternalizedGuideTargetBlock = source.split('        clearExternalizedChatGuideTarget(options) {')[1].split(
        '        createAvatarFloatingUnionTarget',
        1
    )[0];
    const externalizedSetCursorBlock = sliceBetween(
        appInterpageSource,
        /case ['"]yui_guide_set_chat_cursor['"]: \{/,
        /case ['"]yui_guide_chat_cursor_anchor['"]:/
    );
    const externalizedApplyCursorBlock = sliceBetween(
        appInterpageSource,
        'function applyYuiGuideChatCursor(kind, options) {',
        'function applyYuiGuideChatCursorDrag(kind, options) {'
    );
    const prepareBlock = source.split('        async prepareAvatarFloatingScene(scene, options) {')[1].split(
        '        async runDay6PluginOpenAgentPanelFlow(scene) {',
        1
    )[0];
    const day2EntryBlock = day2GuideSource.split("id: 'day2_galgame_entry'")[1].split(
        "id: 'day2_galgame_choices'",
        1
    )[0];
    const day2ChoicesBlock = day2GuideSource.split("id: 'day2_galgame_choices'")[1].split(
        "id: 'day2_wrap'",
        1
    )[0];

    // 没有轮盘可转：拖动演出、按槽位找目标、画弧的光标命令和轮盘圆心全都不在了
    assert.doesNotMatch(source, /runDay3GalgameWheelDragScene|resolveDay3GalgameWheelSlotTarget|rotateCompactToolWheelForGuide|setCompactToolWheelIndexForGuide/);
    assert.doesNotMatch(source, /compact-input-tool-fan|--compact-tool-wheel-center|data-compact-tool-wheel-slot/);
    assert.doesNotMatch(takeoverSource, /arcExternalizedChatCursor|yui_guide_arc_chat_cursor/);
    assert.doesNotMatch(appInterpageSource, /yui_guide_arc_chat_cursor|applyYuiGuideChatCursorArc|buildYuiGuideChatCursorArcMotion|getYuiGuideCompactToolWheelCenterPoint|yuiGuideChatCursorArcRequestToken/);
    assert.doesNotMatch(sceneOrchestratorSource, /rotate-galgame-tool-into-center|shouldSkipExternalizedSceneCursor/);
    assert.doesNotMatch(day2GuideSource, /day2_tool_wheel_rotation|toolWheelRotation|rotate-galgame-tool-into-center/);
    // 「灵感」和道具挂在同一串里：光标从道具直接挪过去，场景准备时先把那一串打开
    assert.match(day2EntryBlock, /target:\s*'chat-galgame'/);
    assert.match(day2EntryBlock, /cursorTarget:\s*'chat-galgame'/);
    assert.match(day2EntryBlock, /cursorAction:\s*'move'/);
    assert.doesNotMatch(day2EntryBlock, /operation:/);
    assert.match(prepareBlock, /scene\.target === 'chat-galgame' \|\| scene\.cursorTarget === 'chat-galgame'[\s\S]*this\.setCompactToolDrawerOpen\(true, 'avatar-floating-guide-prepare-galgame'\)/);

    assert.doesNotMatch(externalizedSetCursorBlock, /isStaleYuiGuideChatCursorCommandForActiveArc/);
    assert.doesNotMatch(externalizedSetCursorBlock, /cancelYuiGuideChatCursorArcForCommand/);
    assert.doesNotMatch(appInterpageSource, /function isStaleYuiGuideChatCursorCommandForActiveArc/);
    assert.doesNotMatch(appInterpageSource, /function cancelYuiGuideChatCursorArcForCommand/);
    const spotlightItemsStart = appInterpageSource.indexOf('function getYuiGuideChatSpotlightItemTargets(kind) {');
    assert.notEqual(spotlightItemsStart, -1);
    const spotlightItemsBlock = getBalancedBlockFrom(appInterpageSource, spotlightItemsStart);
    assert.match(spotlightItemsBlock, /kind === ['"]avatar-tools['"][\s\S]*\.compact-input-tool-item-avatar\[data-avatar-tool-id="fist"\]/);
    assert.match(spotlightItemsBlock, /kind === ['"]avatar-tool-items['"][\s\S]*\.compact-input-tool-item-avatar\[data-avatar-tool-id\]/);
    assert.match(spotlightItemsBlock, /kind === ['"]galgame['"][\s\S]*\.compact-input-tool-item-galgame/);
    assert.doesNotMatch(appInterpageSource, /composer-tool-popover-compact|composer-avatar-tool-quickbar/);
    assert.doesNotMatch(appInterpageSource, /compact-input-tool-item-history/);
    assert.match(appInterpageSource, /function getYuiGuideChatCursorTarget\(kind, options\) \{[\s\S]*normalizedOptions\.targetIndex/);
    assert.match(appInterpageSource, /targets\[Math\.min\(targetIndex, targets\.length - 1\)\]/);
    assert.match(appInterpageSource, /function ensureYuiGuideChatCursorElement\(\) \{[\s\S]*yui-guide-chat-cursor/);
    assert.match(externalizedApplyCursorBlock, /return moveYuiGuideChatCursor\(kind, getYuiGuideChatCursorTargetPoint\(kind, normalizedOptions\), normalizedOptions\)/);
    assert.doesNotMatch(appInterpageSource, /kind === ['"]avatar-tools['"]\) \{[\s\S]*getYuiGuideChatVisibleElement\(['"]#react-chat-window-root \.composer-emoji-btn['"]\)/);
    assert.match(
        pcOverlayMoveBlock,
        /const forcePcOverlayCursorOnly = normalizedOptions\.forcePcOverlay === true[\s\S]*typeof this\.overlayRenderer\.pcOverlayBridge\.moveCursorOnlyTo === 'function';/
    );
    assert.match(
        pcOverlayMoveBlock,
        /if \(this\.shouldForwardCursorToPcOverlay\(\) \|\| forcePcOverlayCursorOnly\) \{/
    );
    assert.match(
        pcOverlayMoveBlock,
        /this\.overlayRenderer\.moveCursorTo\(\s*x,\s*y,\s*durationMs,\s*cursorEffect,\s*cursorEffectDurationMs\s*\);/
    );
    assert.match(
        pcOverlayMoveBlock,
        /this\.overlayRenderer\.pcOverlayBridge\.moveCursorOnlyTo\(\s*x,\s*y,\s*durationMs,\s*cursorEffect,\s*cursorEffectDurationMs\s*\);/
    );
    assert.match(
        externalizedCursorEffectBlock,
        /this\.setHomePcCursorOutputSuppressedForExternalizedChat\(true\);/
    );
    assert.match(
        clearExternalizedGuideTargetBlock,
        /this\.setHomePcCursorOutputSuppressedForExternalizedChat\(false\);/
    );
    assert.match(day2ChoicesBlock, /target:\s*'chat-galgame'/);
    assert.match(day2ChoicesBlock, /cursorTarget:\s*'chat-galgame'/);
    assert.match(day2ChoicesBlock, /cursorAction:\s*'hold'/);
    assert.match(day2ChoicesBlock, /cursorHoldFreezePoint:\s*true/);
    assert.match(day2ChoicesBlock, /cursorHoldSettleMs:\s*260/);
    assert.doesNotMatch(day2ChoicesBlock, /operation:/);
    assert.match(appInterpageSource, /freezePoint:\s*message\.freezePoint === true/);
    assert.match(appInterpageSource, /freezePoint:\s*event\.data\.freezePoint === true/);
    assert.match(appInterpageSource, /(?:var|const) freezePoint = normalizedOptions\.freezePoint === true;/);
    assert.match(externalizedApplyCursorBlock, /if \(freezePoint\) \{\s*yuiGuideChatCursorRequestToken \+= 1;\s*\} else \{/);
    assert.match(appInterpageSource, /yuiGuideChatCursorFrozenScreenPoints\[freezeKey\]/);
    assert.match(appInterpageSource, /if \(expandedForCursor && cursorOptions\.freezePoint !== true\)/);
    assert.match(sceneOrchestratorSource, /externalizedSceneCursorKind[\s\S]*scene\.cursorAction !== 'hold'[\s\S]*setExternalizedChatCursorEffect/);
    assert.doesNotMatch(operationRegistrySource, /tour-mini-game-choice-buttons/);
});

test('day2 avatar tool props cleanup waits for the real narration promise after day swap', () => {
    const operationRegistrySource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/operation-registry.js'), 'utf8');
    const sceneOrchestratorSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scene-orchestrator.js'), 'utf8');
    const day2GuideSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/days/day2-screen-voice-guide.js'), 'utf8');
    const avatarToolsMatch = operationRegistrySource.match(
        /        async runShowAvatarToolsThenHideAfterNarration\(scene, primaryTarget, narrationStartedAt, narrationPromise\) \{([\s\S]*?)\n        async runToggleAvatarToolAfterNarration/
    );
    assert.ok(avatarToolsMatch, 'expected Avatar tools operation to accept the narration promise');
    const avatarToolsBlock = avatarToolsMatch[1];
    const avatarToolsPropsBlock = day2GuideSource.split("id: 'day2_avatar_tools_props'")[1].split(
        "id: 'day2_galgame_entry'",
        1
    )[0];
    const sceneOperationBlock = sceneOrchestratorSource.split(
        'director.runAvatarFloatingSceneOperation('
    )[0];

    assert.match(operationRegistrySource, /runShowAvatarToolsThenHideAfterNarration\([\s\S]*context\.narrationPromise/);
    assert.match(sceneOrchestratorSource, /director\.runAvatarFloatingSceneOperation\(\s*scene,\s*primaryTarget,\s*narrationStartedAt,\s*narrationPromise\s*\)/);
    assert.match(sceneOrchestratorSource, /playback\.narrationStartedAt,\s*playback\.narrationPromise/);
    assert.match(avatarToolsBlock, /await waitForNarrationPromise\(\);/);
    // 光标按台词的长短在三个道具上各停一会儿，但收尾等的是真的念完，不是估出来的时长
    assert.match(avatarToolsBlock, /await tourProps\(\);\s*\}?\s*await waitForNarrationPromise\(\);[\s\S]*setChatAvatarToolMenuOpen\(false/);
    assert.doesNotMatch(avatarToolsBlock, /durationMs - elapsedMs/);
    assert.match(avatarToolsPropsBlock, /afterSceneDelayMs:\s*0/);
    assert.match(sceneOrchestratorSource, /scene\.afterSceneDelayMs/);
    assert.doesNotMatch(sceneOperationBlock, /director\.runAvatarFloatingSceneOperation\(scene,\s*primaryTarget,\s*narrationStartedAt\)/);
});

test('templates and frontend harness load OperationRegistry before Director', () => {
    const templatePaths = [
        path.join(repoRoot, 'templates', 'index.html'),
        path.join(repoRoot, 'templates', 'api_key_settings.html'),
        path.join(repoRoot, 'templates', 'memory_browser.html')
    ];
    for (const templatePath of templatePaths) {
        const templateSource = fs.readFileSync(templatePath, 'utf8');
        const registryIndex = templateSource.indexOf('/static/tutorial/core/operation-registry.js');
        const directorIndex = templateSource.indexOf('/static/tutorial/yui-guide/director/bootstrap.js');
        assert.notStrictEqual(registryIndex, -1, `${templatePath} should load tutorial/core/operation-registry.js`);
        assert.notStrictEqual(directorIndex, -1, `${templatePath} should load tutorial/yui-guide/director parts`);
        assert.ok(registryIndex < directorIndex, `${templatePath} should load OperationRegistry before Director`);
    }

    const harnessSource = fs.readFileSync(
        path.join(repoRoot, 'tests', 'frontend', 'test_home_prompt_flow.py'),
        'utf8'
    );
    const dependencyBlock = harnessSource.split('_YUI_DIRECTOR_DEPENDENCIES = (')[1].split(')', 1)[0];
    assert.match(dependencyBlock, /"tutorial\/visual\/resistance-controllers\.js",\s*"tutorial\/core\/operation-registry\.js",/);
});

test('director routes final teardown through performFullCleanup helper', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const directorSource = source.split('    class YuiGuideDirector {')[1];
    const destroyBlock = directorSource.split('        destroy() {')[1].split(
        '        onKeyDown(event) {',
        1
    )[0];

    assert.match(source, /performFullCleanup\(options\) \{/);
    assert.match(destroyBlock, /this\.performFullCleanup\(\{\s*destroyInteractionTakeover: true,\s*destroyOverlay: true\s*\}\);/);
    assert.doesNotMatch(destroyBlock, /this\.overlay\.hidePluginPreview\(\);\s*this\.overlay\.hideBubble\(\);\s*this\.overlay\.setAngry\(false\);\s*this\.setTutorialTakingOver\(false\);/);
});

test('tutorial teardown removes DOM overlay residue and blocks late overlay recreation', () => {
    const overlaySource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/overlay.js'), 'utf8');
    const ensureRootBlock = overlaySource.split('        ensureRoot() {')[1].split(
        '        syncControlBanner() {',
        1
    )[0];
    const destroyBlock = overlaySource.split('        destroy() {')[1].split(
        '    window.YuiGuideOverlay = YuiGuideOverlay;',
        1
    )[0];

    assert.match(overlaySource, /this\.lifecycleEpoch = Number\([\s\S]*__NEKO_YUI_GUIDE_OVERLAY_LIFECYCLE_EPOCH__/);
    assert.match(overlaySource, /this\.destroyed = false;/);
    assert.match(overlaySource, /isTutorialLifecycleCurrent\(\) \{[\s\S]*return currentEpoch === this\.lifecycleEpoch;/);
    assert.match(ensureRootBlock, /if \(!this\.isTutorialLifecycleCurrent\(\)\) \{[\s\S]*this\.root = null;[\s\S]*return null;/);
    assert.doesNotMatch(ensureRootBlock, /staleRoot|\.remove\(\)/);
    assert.match(destroyBlock, /__NEKO_YUI_GUIDE_OVERLAY_LIFECYCLE_EPOCH__[\s\S]*\+ 1;/);
    assert.match(destroyBlock, /if \(this\.destroyed\) \{\s*return;\s*\}[\s\S]*this\.destroyed = true;/);
    assert.doesNotMatch(overlaySource, /^\s*this\.ensureRoot\(\);/m);
    assert.match(overlaySource, /if \(!this\.ensureRoot\(\)\) return;/);
});

test('director routes scene and chat stream timers through scoped resources', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const constructorBlock = source.split('    class YuiGuideDirector {')[1].split(
        '            this.keydownHandler = this.onKeyDown.bind(this);',
        1
    )[0];
    const clearSceneTimersBlock = source.split('        clearSceneTimers() {')[1].split(
        '        clearGuideChatStreamTimers() {',
        1
    )[0];
    const clearGuideChatStreamTimersBlock = source.split('        clearGuideChatStreamTimers() {')[1].split(
        '        scheduleGuideChatStream(callback, delayMs) {',
        1
    )[0];
    const scheduleGuideChatStreamBlock = source.split('        scheduleGuideChatStream(callback, delayMs) {')[1].split(
        '        schedule(callback, delayMs) {',
        1
    )[0];
    const scheduleBlock = source.split('        schedule(callback, delayMs) {')[1].split(
        '        clearNarrationResumeTimer() {',
        1
    )[0];

    assert.match(source, /function createYuiGuideScopedTutorialResources\(\) \{/);
    assert.match(constructorBlock, /this\.sceneResources = createYuiGuideScopedTutorialResources\(\);/);
    assert.match(constructorBlock, /this\.guideChatStreamResources = createYuiGuideScopedTutorialResources\(\);/);
    assert.match(clearSceneTimersBlock, /this\.sceneResources\.destroy\(\)/);
    assert.match(clearSceneTimersBlock, /this\.sceneResources = createYuiGuideScopedTutorialResources\(\);/);
    assert.match(clearGuideChatStreamTimersBlock, /this\.guideChatStreamResources\.destroy\(\)/);
    assert.match(clearGuideChatStreamTimersBlock, /this\.guideChatStreamResources = createYuiGuideScopedTutorialResources\(\);/);
    assert.match(scheduleGuideChatStreamBlock, /this\.guideChatStreamResources\.setTimeout\(/);
    assert.match(scheduleBlock, /this\.sceneResources\.setTimeout\(/);
    assert.doesNotMatch(scheduleGuideChatStreamBlock, /window\.setTimeout/);
    assert.doesNotMatch(scheduleBlock, /window\.setTimeout/);
});

test('manager keeps Yui-only lifecycle resources and excludes legacy driver tutorial code', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const constructorBlock = source.split('class UniversalTutorialManager {')[1].split('    logTutorialFlow(', 1)[0];
    const destroyBlock = source.split("    async destroy(reason = 'destroy') {")[1].split(
        '    broadcastYuiGuideTerminationRequest',
        1
    )[0];
    const viewportWatcherBlock = source.split('    ensureTutorialLive2dViewportPlacementWatcher() {')[1].split(
        '    clearTutorialLive2dViewportPlacementWatcher() {',
        1
    )[0];
    const clearViewportWatcherBlock = source.split('    clearTutorialLive2dViewportPlacementWatcher() {')[1].split(
        '    beginTutorialAvatarOverride(options = {}) {',
        1
    )[0];
    const scrollBlock = source.split('    blockTutorialScroll() {')[1].split(
        '    unblockTutorialScroll() {',
        1
    )[0];
    const unblockScrollBlock = source.split('    unblockTutorialScroll() {')[1].split(
        '    resetTutorialStartState() {',
        1
    )[0];
    const startBlock = source.split('    startTutorial() {')[1].split(
        '    resetTutorialStartState() {',
        1
    )[0];

    assert.match(source, /function createUniversalTutorialScopedResources\(\) \{/);
    assert.match(source, /window\.YuiGuideCommon\.createScopedTutorialResources/);
    assert.match(source, /setInterval\(callback, delayMs\) \{/);
    assert.match(source, /clearInterval\(intervalId\) \{/);
    assert.match(constructorBlock, /this\.managerResources = createUniversalTutorialScopedResources\(\);/);
    assert.match(constructorBlock, /this\.managerResources\.addEventListener\(\s*window,\s*'neko:yui-guide:desktop-skip-request'/);
    assert.doesNotMatch(constructorBlock, /window\.addEventListener\('neko:yui-guide:desktop-skip-request'/);
    assert.match(destroyBlock, /this\.managerResources\.destroy\(\)/);
    assert.doesNotMatch(destroyBlock, /window\.removeEventListener\('neko:yui-guide:desktop-skip-request'/);

    assert.match(viewportWatcherBlock, /this\._tutorialViewportPlacementResources = createUniversalTutorialScopedResources\(\);/);
    assert.match(viewportWatcherBlock, /this\._tutorialViewportPlacementResources\.setTimeout\(/);
    assert.match(viewportWatcherBlock, /this\._tutorialViewportPlacementResources\.addEventListener\(window,\s*'resize'/);
    assert.match(viewportWatcherBlock, /this\._tutorialViewportPlacementResources\.addEventListener\(window,\s*'electron-display-changed'/);
    assert.doesNotMatch(viewportWatcherBlock, /window\.addEventListener\('resize'/);
    assert.doesNotMatch(viewportWatcherBlock, /this\._tutorialViewportPlacementResizeTimer = setTimeout\(/);
    assert.match(clearViewportWatcherBlock, /this\._tutorialViewportPlacementResources\.destroy\(\)/);
    assert.doesNotMatch(clearViewportWatcherBlock, /window\.removeEventListener\('resize'/);

    assert.match(scrollBlock, /this\._tutorialScrollBlockResources = createUniversalTutorialScopedResources\(\);/);
    assert.match(scrollBlock, /this\._tutorialScrollBlockResources\.addEventListener\(window,\s*'wheel'/);
    assert.match(unblockScrollBlock, /this\._tutorialScrollBlockResources\.destroy\(\)/);
    assert.doesNotMatch(scrollBlock, /window\.addEventListener\('wheel'/);
    assert.doesNotMatch(unblockScrollBlock, /window\.removeEventListener\('wheel'/);

    assert.match(source, /getHomeAvatarFloatingGuideStartRound\(options = \{\}\) \{/);
    assert.match(source, /candidates\.push\(state\.pendingRound, state\.manualResetRound, 1\);/);
    assert.match(startBlock, /const round = this\.getHomeAvatarFloatingGuideLaunchRound\(\);/);
    assert.match(startBlock, /this\.startAvatarFloatingGuideRound\(round, \{/);
    assert.doesNotMatch(source, /startYuiGuideSceneSequence|getDirectYuiGuideSceneIdsForCurrentPage|getPendingYuiGuideResumeScene/);
    assert.doesNotMatch(source, /callYuiGuideDirector|notifyYuiGuideStepEnter|notifyYuiGuideStepLeave/);
    assert.doesNotMatch(source, /waitForDriver|initDriver|getDriverConfig|recreateDriverWithI18n|startTutorialSteps|onStepChange/);
    assert.doesNotMatch(source, /blockNekoTutorialClickEvent|blockTutorialPointerEvent|getStepsForPage|getModelManagerSteps|getCharaManagerSteps/);
    assert.doesNotMatch(source, /driver-popover|driver-overlay|driver-highlight|neko-tutorial-driver/);
});

test('director uses SpotlightController facade for guide highlight operations', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const visualControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/controllers.js'), 'utf8');
    const spotlightControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/spotlight-controller.js'), 'utf8');
    const resistanceControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/resistance-controllers.js'), 'utf8');
    const directorSource = source.split('    class YuiGuideDirector {')[1];
    const pauseCoordinatorBlock = resistanceControllerSource.split('    class PauseCoordinator {')[1].split(
        '    class TutorialTerminationRouter {',
        1
    )[0];
    const constructorBlock = directorSource.split(
        '            this.cursorAnchorStore = new CursorAnchorStore();',
        1
    )[0];
    const highlightWrapperBlock = directorSource.split('        getElementRect(element) {')[1].split(
        '        clearIntroFlow() {',
        1
    )[0];
    const resistancePauseBlock = directorSource.split('        pauseCurrentSceneForResistance() {')[1].split(
        '        resumeCurrentSceneAfterResistance() {',
        1
    )[0];
    const resistanceResumeBlock = directorSource.split('        resumeCurrentSceneAfterResistance() {')[1].split(
        '        waitUntilSceneResumed() {',
        1
    )[0];
    const destroyBlock = directorSource.split('        destroy() {')[1].split(
        '        onKeyDown(event) {',
        1
    )[0];

    assert.match(spotlightControllerSource, /class SpotlightController/);
    assert.match(visualControllerSource, /spotlightControllerApi\.SpotlightController/);
    assert.match(resistanceControllerSource, /class PauseCoordinator/);
    assert.match(source, /const PauseCoordinator = TutorialResistanceControllers\.PauseCoordinator;/);
    assert.doesNotMatch(source, /    class PauseCoordinator \{/);
    assert.doesNotMatch(constructorBlock, /this\.highlightController\s*=/);
    assert.match(constructorBlock, /this\.spotlightController = new TutorialVisualControllers\.SpotlightController\(TutorialVisualControllers\.createHighlightController\(\{/);
    assert.match(resistancePauseBlock, /this\.pauseCoordinator\.pauseForResistance\(\);/);
    assert.match(resistancePauseBlock, /preserveExternalizedChatSpotlightDuringResistance\(\);/);
    assert.match(constructorBlock, /registry: this\.targetGeometryRegistry/);
    assert.match(constructorBlock, /this\.pauseCoordinator = new PauseCoordinator\(\{/);
    assert.match(highlightWrapperBlock, /this\.spotlightController\.applyGuideHighlights\(config\)/);
    assert.match(highlightWrapperBlock, /this\.spotlightController\.clearAllExtraSpotlights\(\)/);
    assert.match(resistancePauseBlock, /this\.pauseCoordinator\.pauseForResistance\(\)/);
    assert.match(resistanceResumeBlock, /this\.pauseCoordinator\.resumeAfterResistance\(\)/);
    assert.doesNotMatch(resistancePauseBlock, /this\.cursor\.pause\(\)/);
    assert.doesNotMatch(resistancePauseBlock, /this\.cursor\.cancel\(\)/);
    assert.doesNotMatch(resistancePauseBlock, /this\.spotlightController\.pause\(\)/);
    assert.doesNotMatch(resistanceResumeBlock, /this\.cursor\.resume\(\)/);
    assert.doesNotMatch(resistanceResumeBlock, /this\.spotlightController\.resume\(\)/);
    assert.match(pauseCoordinatorBlock, /this\.pauseTokens = new Map\(\);/);
    assert.match(pauseCoordinatorBlock, /registerPauseToken\(name,\s*token\) \{/);
    assert.match(pauseCoordinatorBlock, /this\.registerPauseToken\('cursor',\s*normalizedOptions\.cursor\);/);
    assert.match(pauseCoordinatorBlock, /this\.registerPauseToken\('spotlight',\s*normalizedOptions\.spotlightController\);/);
    assert.match(pauseCoordinatorBlock, /pauseForResistance\(\) \{/);
    assert.match(pauseCoordinatorBlock, /this\.pauseTokens\.forEach\(\(token\) => \{/);
    assert.match(pauseCoordinatorBlock, /token\.pause\(\);/);
    assert.match(pauseCoordinatorBlock, /resumeAfterResistance\(\) \{/);
    assert.match(pauseCoordinatorBlock, /token\.resume\(\);/);
    assert.doesNotMatch(pauseCoordinatorBlock, /this\.cursor\.pause\(\)/);
    assert.doesNotMatch(pauseCoordinatorBlock, /this\.spotlightController\.pause\(\)/);
    assert.doesNotMatch(pauseCoordinatorBlock, /this\.cursor\.resume\(\)/);
    assert.doesNotMatch(pauseCoordinatorBlock, /this\.spotlightController\.resume\(\)/);
    assert.match(destroyBlock, /this\.spotlightController\.destroy\(\)/);
    assert.doesNotMatch(highlightWrapperBlock, /this\.highlightController\.applyGuideHighlights\(config\)/);
});

test('director registers settings side panels as pause tokens', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const resistanceControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/resistance-controllers.js'), 'utf8');
    const directorSource = source.split('    class YuiGuideDirector {')[1];
    const sidebarControllerBlock = resistanceControllerSource.split('    class SidebarPauseController {')[1].split(
        '    class PauseCoordinator {',
        1
    )[0];
    const constructorBlock = directorSource.split(
        '            this.cursorAnchorStore = new CursorAnchorStore();',
        1
    )[0];
    const ensureSettingsBlock = directorSource.split('        async ensureAvatarFloatingSettingsSidePanel(type, options) {')[1].split(
        '        async ensureAvatarFloatingAgentSidePanel(toggleId) {',
        1
    )[0];
    const ensureCharacterBlock = directorSource.split('        async ensureCharacterSettingsSidePanelVisible() {')[1].split(
        '        collapseCharacterSettingsSidePanel() {',
        1
    )[0];
    const collapseCharacterBlock = directorSource.split('        collapseCharacterSettingsSidePanel() {')[1].split(
        '        normalizeHighlightTarget(target, fallbackKey) {',
        1
    )[0];

    assert.match(resistanceControllerSource, /class SidebarPauseController/);
    assert.match(source, /const SidebarPauseController = TutorialResistanceControllers\.SidebarPauseController;/);
    assert.doesNotMatch(source, /    class SidebarPauseController \{/);
    assert.match(sidebarControllerBlock, /trackPanel\(panel\) \{/);
    assert.match(sidebarControllerBlock, /getPauseToken\(\) \{/);
    assert.match(sidebarControllerBlock, /pause\(\) \{/);
    assert.match(sidebarControllerBlock, /resume\(\) \{/);
    assert.match(sidebarControllerBlock, /data-yui-guide-sidebar-paused/);
    assert.match(constructorBlock, /this\.sidebarPauseController = new SidebarPauseController\(\{/);
    assert.match(constructorBlock, /this\.pauseCoordinator\.registerPauseToken\('sidebar',\s*this\.sidebarPauseController\.getPauseToken\(\)\);/);
    assert.match(ensureSettingsBlock, /const skipOpenSettingsPanel = !!\(options && options\.skipOpenSettingsPanel\);/);
    assert.match(ensureSettingsBlock, /if \(!skipOpenSettingsPanel\) \{[\s\S]*const opened = await this\.openSettingsPanel\(\);/);
    assert.match(ensureSettingsBlock, /if \(!opened\) \{[\s\S]*return null;[\s\S]*if \(this\.isStopping\(\)\) \{[\s\S]*return null;/);
    assert.match(ensureSettingsBlock, /this\.sidebarPauseController\.trackPanel\(panel\);/);
    assert.match(
        ensureSettingsBlock,
        /this\.sidebarPauseController\.trackPanel\(panel\);[\s\S]*this\.refreshAvatarFloatingSettingsPanelLayout\(panel\);[\s\S]*if \(shouldContinue && !shouldContinue\(\)\) \{[\s\S]*return null;[\s\S]*const expanded = await this\.expandAvatarFloatingSidePanel/
    );
    assert.match(ensureCharacterBlock, /this\.sidebarPauseController\.trackPanel\(sidePanel\);/);
    assert.match(collapseCharacterBlock, /this\.sidebarPauseController\.trackPanel\(sidePanel\);/);
});

test('director routes termination requests through TutorialTerminationRouter', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const resistanceControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/resistance-controllers.js'), 'utf8');
    const directorSource = source.split('    class YuiGuideDirector {')[1];
    const routerBlock = resistanceControllerSource.split('    class TutorialTerminationRouter {')[1];
    const constructorBlock = directorSource.split(
        '            this.keydownHandler = this.onKeyDown.bind(this);',
        1
    )[0];
    const requestTerminationBlock = directorSource.split('        requestTermination(reason, tutorialReason) {')[1].split(
        '        skip(reason, tutorialReason) {',
        1
    )[0];
    const skipBlock = directorSource.split('        skip(reason, tutorialReason) {')[1].split(
        '        destroy() {',
        1
    )[0];
    const pageHideBlock = directorSource.split('        onPageHide() {')[1].split(
        '        hasOpenSystemDialog() {',
        1
    )[0];
    const pluginSkipBlock = directorSource.split('        async handlePluginDashboardSkipRequest(data) {')[1].split(
        '        onWindowMessage(event) {',
        1
    )[0];

    assert.match(resistanceControllerSource, /class TutorialTerminationRouter/);
    assert.match(source, /const TutorialTerminationRouter = TutorialResistanceControllers\.TutorialTerminationRouter;/);
    assert.doesNotMatch(source, /    class TutorialTerminationRouter \{/);
    assert.match(constructorBlock, /this\.terminationRouter = new TutorialTerminationRouter\(this\);/);
    assert.match(routerBlock, /requestTermination\(reason,\s*tutorialReason\) \{/);
    assert.match(routerBlock, /skip\(reason,\s*tutorialReason\) \{/);
    assert.match(routerBlock, /async handlePluginDashboardSkipRequest\(data\) \{/);
    assert.doesNotMatch(routerBlock, /director\.beginTerminationVisualCleanup\(\);/);
    assert.doesNotMatch(routerBlock, /requestAvatarFloatingGuideCooperativeEnd\(finalReason\)/);
    assert.match(routerBlock, /director\.recordAvatarFloatingGuideRoundEndForTermination\(finalReason\);/);
    assert.match(routerBlock, /typeof director\.tutorialManager\.requestTutorialEnd === 'function'/);
    assert.match(routerBlock, /return director\.tutorialManager\.requestTutorialEnd\(finalReason\);/);
    assert.match(routerBlock, /return director\.tutorialManager\.requestTutorialDestroy\(finalReason\);/);
    assert.match(routerBlock, /director\.tutorialManager\.handleTutorialSkipRequest\(\)/);
    assert.match(routerBlock, /await director\.skip\('skip', 'skip'\);/);
    assert.match(routerBlock, /director\.forwardPluginDashboardSkipRequestToButton\(detail\)/);
    assert.match(requestTerminationBlock, /return this\.terminationRouter\.requestTermination\(reason,\s*tutorialReason\);/);
    assert.match(skipBlock, /return this\.terminationRouter\.skip\(reason,\s*tutorialReason\);/);
    assert.match(pageHideBlock, /this\.tutorialManager\.requestTutorialEnd\('pagehide'\)/);
    assert.match(pageHideBlock, /try \{/);
    assert.match(pageHideBlock, /pagehide tutorial end threw/);
    assert.match(pageHideBlock, /this\.destroy\(\);/);
    assert.match(pluginSkipBlock, /return this\.terminationRouter\.handlePluginDashboardSkipRequest\(data\);/);
    assert.doesNotMatch(requestTerminationBlock, /beginTerminationVisualCleanup/);
    assert.doesNotMatch(skipBlock, /recordExperienceMetric\('skip'/);
    assert.doesNotMatch(pluginSkipBlock, /forwardPluginDashboardSkipRequestToButton/);
});

test('termination router lets Day1 skip record the guide end marker for voice branch timing', () => {
    const { TutorialTerminationRouter } = loadResistanceControllers();
    const calls = [];
    const director = {
        destroyed: false,
        terminationRequested: false,
        clearPendingGuideMessageAction() {
            calls.push('clear-action');
        },
        setGuideChatInputLocked(locked, reason) {
            calls.push(['input', locked, reason]);
        },
        notifyPluginDashboardTerminationRequested(reason) {
            calls.push(['plugin-terminate', reason]);
        },
        recordAvatarFloatingGuideRoundEndForTermination(reason) {
            calls.push(['round-end-for-termination', reason]);
        },
        closePluginDashboardWindowIfCreatedByGuide() {
            calls.push('close-plugin');
            return Promise.resolve();
        },
        cancelActiveNarration() {
            calls.push('cancel-narration');
        },
        resumeCurrentSceneAfterResistance() {
            calls.push('resume-scene');
        },
        tutorialManager: {
            requestTutorialEnd(reason) {
                calls.push(['manager-end', reason]);
                return 'ended';
            }
        }
    };
    const router = new TutorialTerminationRouter(director);

    const result = router.requestTermination('skip', 'skip');

    assert.equal(result, 'ended');
    assert.deepEqual(calls, [
        'clear-action',
        ['input', false, 'avatar-floating-guide-skip'],
        ['plugin-terminate', 'skip'],
        ['round-end-for-termination', 'skip'],
        'close-plugin',
        'cancel-narration',
        'resume-scene',
        ['manager-end', 'skip']
    ]);
});

test('universal manager records Day1 usage end marker when tutorial skip bypasses director router', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const tutorialEndBlock = managerSource.split('    onTutorialEnd() {')[1].split(
        '        // 标记用户已看过该页面的引导',
        1
    )[0];

    assert.match(managerSource, /const AVATAR_FLOATING_GUIDE_USAGE_STORAGE_KEY = 'neko_avatar_floating_guide_usage_v1';/);
    assert.match(managerSource, /function recordAvatarFloatingGuideUsageRoundEnd\(day\) \{/);
    assert.match(tutorialEndBlock, /if \(avatarFloatingEndState\.day === 1\) \{\s*recordAvatarFloatingGuideUsageRoundEnd\(1\);/);
});

test('tutorial skip button reuses the manager tutorial end lifecycle', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const resistanceControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/resistance-controllers.js'), 'utf8');
    const skipBlock = managerSource.split('    handleTutorialSkipRequest() {')[1].split(
        '    /**\n     * 移除「跳过」按钮',
        1
    )[0];
    const cooperativeEndBlock = managerSource.split('    requestAvatarFloatingGuideCooperativeEnd(reason = ')[1].split(
        '    handleDesktopYuiGuideSkipRequest(event) {',
        1
    )[0];
    const ensureDirectorBlock = managerSource.split('    ensureYuiGuideDirector() {')[1].split(
        '        if (!this.isYuiGuideEnabledForPage()) {',
        1
    )[0];
    const avatarInteractionRestoreBlock = managerSource.split(
        "    restoreAvatarFloatingModelInteractionState(reason = 'tutorial-ended') {"
    )[1].split(
        '    applyTutorialChatIdentityOverride(detail) {',
        1
    )[0];
    const teardownBlock = managerSource.split('    _teardownTutorialUI() {')[1].split(
        '    /**\n     * 恢复所有在引导中修改过的元素',
        1
    )[0];
    const routerBlock = resistanceControllerSource.split('    class TutorialTerminationRouter {')[1].split(
        '    class TutorialResetInterruptController {',
        1
    )[0];

    assert.doesNotMatch(skipBlock, /director\.skip\('skip', 'skip'\)/);
    assert.doesNotMatch(skipBlock, /const director = this\.yuiGuideDirector;/);
    assert.doesNotMatch(skipBlock, /\.then\(\(\) => \{\s*this\.requestTutorialDestroy\('skip'\);/);
    assert.doesNotMatch(skipBlock, /this\.clearAllTutorialLifecycles\('skip'\);/);
    assert.match(skipBlock, /return Promise\.resolve\(this\.requestTutorialEnd\('skip'\)\);/);
    assert.match(ensureDirectorBlock, /this\.yuiGuideDirector\.destroyed \|\| this\.yuiGuideDirector\.terminationRequested/);
    assert.match(ensureDirectorBlock, /this\.yuiGuideDirector\.destroy\(\);/);
    assert.match(ensureDirectorBlock, /this\.yuiGuideDirector = null;/);
    assert.doesNotMatch(cooperativeEndBlock, /this\.setTutorialEndReason\(reason\);/);
    assert.doesNotMatch(cooperativeEndBlock, /this\.clearPcTutorialGlobalOverlay\(reason\);/);
    assert.doesNotMatch(cooperativeEndBlock, /this\.invalidateTutorialInteractionApply\(reason\);/);
    assert.match(cooperativeEndBlock, /return this\.requestTutorialEnd\(reason\);/);
    assert.doesNotMatch(cooperativeEndBlock, /return this\.onTutorialEnd\(\);/);
    assert.match(managerSource, /snapshotAvatarFloatingModelInteractionState\(reason = 'tutorial-started'\)/);
    assert.match(managerSource, /this\.snapshotAvatarFloatingModelInteractionState\('avatar-floating-guide-start'\);/);
    assert.match(avatarInteractionRestoreBlock, /const snapshot = this\._avatarFloatingModelLockSnapshot/);
    assert.match(avatarInteractionRestoreBlock, /if \(kind === 'live2d' \|\| kind === 'pngtuber'\)[\s\S]*?\.setLocked\(!!locked,\s*\{\s*updateFloatingButtons:\s*false\s*\}\);/);
    assert.match(avatarInteractionRestoreBlock, /restoreKindLock\('live2d',\s*snapshot\.live2d,\s*'Live2D'\);/);
    assert.match(avatarInteractionRestoreBlock, /restoreKindLock\('vrm',\s*snapshot\.vrm,\s*'VRM'\);/);
    assert.match(avatarInteractionRestoreBlock, /restoreKindLock\('mmd',\s*snapshot\.mmd,\s*'MMD'\);/);
    assert.match(avatarInteractionRestoreBlock, /restoreKindLock\('pngtuber',\s*snapshot\.pngtuber,\s*'PNGTuber'\);/);
    assert.match(managerSource, /pointerEvents:\s*\{/);
    assert.match(managerSource, /vrmCanvas: readPointerEvents\('vrm-canvas'\)/);
    assert.match(managerSource, /mmdCanvas: readPointerEvents\('mmd-canvas'\)/);
    assert.match(avatarInteractionRestoreBlock, /const hasSnapshotPointerEvents = snapshot\.pointerEvents/);
    assert.match(avatarInteractionRestoreBlock, /const snapshotPointerEvents = hasSnapshotPointerEvents \? snapshot\.pointerEvents\[pointerKey\] : null;/);
    assert.match(avatarInteractionRestoreBlock, /function restoreAvatarPointerEvents\(element, elementId, snapshotPointerEvents, hasSnapshotPointerEvents\)/);
    assert.match(avatarInteractionRestoreBlock, /const isActiveAvatarContainer = elementId === `\$\{activePrefix\}-container`;/);
    assert.match(avatarInteractionRestoreBlock, /if \(isActiveAvatarContainer && \(activePrefix === 'live2d' \|\| activePrefix === 'pngtuber'\)\) \{[\s\S]*?element\.style\.setProperty\('pointer-events', 'none', 'important'\);[\s\S]*?return;/);
    assert.match(avatarInteractionRestoreBlock, /element\.style\.pointerEvents = snapshotPointerEvents;/);
    assert.match(avatarInteractionRestoreBlock, /restoreAvatarPointerEvents\(element, elementId, snapshotPointerEvents, hasSnapshotPointerEvents\);/);
    assert.doesNotMatch(avatarInteractionRestoreBlock, /element\.style\.pointerEvents = snapshot\.pointerEvents\[pointerKey\] \|\| '';/);
    assert.match(avatarInteractionRestoreBlock, /activePrefix === 'live2d' \|\| activePrefix === 'pngtuber'/);
    assert.match(managerSource, /modelType === 'live3d'/);
    assert.match(managerSource, /live3d_sub_type/);
    assert.match(teardownBlock, /this\.restoreAvatarFloatingModelInteractionState\('teardown-early'\);/);
    // 最终恢复必须先判断猫咪业务形态，不能把旧 DOM 的穿透样式直接应用到重载后的模型。
    assert.match(teardownBlock, /\.then\(\(\) => this\.restoreAvatarFloatingModelStateAfterTutorial\(\)\)/);
    assert.match(managerSource, /goodbyeActive:/);
    assert.match(avatarInteractionRestoreBlock, /window\.dispatchEvent\(new CustomEvent\('live2d-goodbye-click'/);
    assert.match(avatarInteractionRestoreBlock, /this\._avatarFloatingModelLockSnapshot = null;/);
    assert.doesNotMatch(routerBlock, /requestAvatarFloatingGuideCooperativeEnd\(finalReason\)/);
    assert.match(routerBlock, /return director\.tutorialManager\.requestTutorialEnd\(finalReason\);/);
    assert.match(routerBlock, /return director\.tutorialManager\.requestTutorialDestroy\(finalReason\);/);
    assert.match(routerBlock, /await director\.skip\('skip', 'skip'\);/);
    assert.doesNotMatch(routerBlock, /director\.beginTerminationVisualCleanup\(\);/);
    assert.match(resistanceControllerSource, /director\.requestTermination\(source \|\| 'angry_exit', 'angry_exit'\);/);
    assert.match(resistanceControllerSource, /minDurationMs:\s*Number\.isFinite\(angryExitNarrationDurationMs\)/);
});

test('return petal transition cancels immediately when tutorial is skipped', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/petal-transition-controller.js'), 'utf8');
    const cancelBlock = source.split('        isCancelled() {')[1].split(
        '        waitForNarrationEnd(durationMs) {',
        1
    )[0];
    const waitBlock = source.split('        waitForNarrationEnd(durationMs) {')[1].split(
        '        async finishTransition(transition) {',
        1
    )[0];
    const finishBlock = source.split('        async finishTransition(transition) {')[1].split(
        '        async executeReturnTransition(options) {',
        1
    )[0];
    const cancelledFinishBlock = finishBlock.split('            if (this.isCancelled()) {')[1].split(
        '            if (typeof transition.done',
        1
    )[0];
    const executeBlock = source.split('        async executeReturnTransition(options) {')[1].split(
        '        fadeReturnModelOut(durationMs) {',
        1
    )[0];

    assert.match(cancelBlock, /typeof director\.isStopping === 'function'/);
    assert.match(cancelBlock, /director\.isStopping\(\)/);
    assert.match(waitBlock, /if \(this\.isCancelled\(\)\) \{[\s\S]*?resolve\(false\);/);
    assert.match(source, /cancelWhenStopped\(promise\) \{/);
    assert.match(source, /fadePromise = this\.cancelWhenStopped\(fadeModelOut\(baseTransitionDurationMs\)\);/);
    assert.match(finishBlock, /const completed = await this\.cancelWhenStopped\(transition\.done\(\)\);/);
    assert.match(finishBlock, /if \(completed === false\) \{[\s\S]*transition\.finish\(\);[\s\S]*return;/);
    assert.match(executeBlock, /const loadedPetalSequence = await this\.cancelWhenStopped\(petalSequencePromise\);/);
    assert.match(executeBlock, /if \(this\.isCancelled\(\)\) \{[\s\S]*await this\.finishTransition\(transition\);[\s\S]*return;/);
    assert.match(cancelledFinishBlock, /transition\.finish\(\);/);
    assert.match(cancelledFinishBlock, /return;/);
    assert.doesNotMatch(cancelledFinishBlock, /transition\.done\(\)/);
    assert.match(executeBlock, /if \(this\.isCancelled\(\)\) \{[\s\S]*?return;/);
    assert.match(executeBlock, /await this\.finishTransition\(transition\);/);
    assert.doesNotMatch(executeBlock, /await finishTransition\(transition\);/);
});

test('avatar floating auto-start rechecks current due round before delayed launch', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const maybeAutoBlock = managerSource.split('    async maybeStartAvatarFloatingGuideAutoRound(delayMs = 1200) {')[1].split(
        '    ensureTutorialSkipController() {',
        1
    )[0];
    const pendingCheckBlock = managerSource.split(
        '    isAvatarFloatingGuideRoundPendingAutoStart(day) {'
    )[1].split(
        '    isAvatarFloatingGuideRoundRegistered(day) {',
        1
    )[0];
    assert.ok(pendingCheckBlock, 'expected manager to expose stale auto-start pending guard');

    assert.match(maybeAutoBlock, /if \(!this\.isAvatarFloatingGuideRoundPendingAutoStart\(round\)\) \{[\s\S]*?return;\s*\}/);
    assert.match(pendingCheckBlock, /const state = loadAvatarFloatingGuideState\(\);/);
    assert.match(pendingCheckBlock, /if \(state\.manualResetRound\) \{[\s\S]*?return state\.manualResetRound === round;[\s\S]*?\}/);
    assert.match(pendingCheckBlock, /return this\.getNextAvatarFloatingGuideAutoRound\(\) === round;/);
    assert.match(pendingCheckBlock, /getSevenDayTutorialStateApi\(\)\.isRoundSettled\(state, round\)/);
    assert.doesNotMatch(pendingCheckBlock, /state\.pendingRound\s*\|\|/);
    assert.doesNotMatch(pendingCheckBlock, /state\.pendingRound === round/);
    assert.doesNotMatch(pendingCheckBlock, /state\.lastAutoShownRound === round/);
    assert.doesNotMatch(pendingCheckBlock, /state\.lastAutoShownDate === today/);
});

test('avatar floating auto-start reserves the round before long playback can be refreshed', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const startRoundBlock = managerSource.split('    async startAvatarFloatingGuideRound(day, options = {}) {')[1].split(
        '    async waitForTutorialTeardownSettled(reason = ',
        1
    )[0];
    const autoReservationIndex = startRoundBlock.indexOf("if (source === 'auto')");
    const setCurrentIndex = startRoundBlock.indexOf('this.setAvatarFloatingGuideCurrentRound(round);');

    assert.notEqual(autoReservationIndex, -1, 'auto round starts should reserve same-day playback before long narration');
    assert.notEqual(setCurrentIndex, -1, 'round starts should still persist current round state');
    assert.ok(autoReservationIndex < setCurrentIndex, 'auto reservation should be written before pending/current round state');
    assert.match(startRoundBlock, /if \(source === 'auto'\) \{[\s\S]*?this\.markAvatarFloatingGuideRoundAutoShown\(round, autoReservationId\);[\s\S]*?\}/);
    assert.match(startRoundBlock, /this\.rollbackAvatarFloatingGuideRoundAutoShown\(round, autoReservationId\)/);
});

test('avatar floating auto due calculation ignores runtime pending round after refresh', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const stateSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/seven-day-state.js'), 'utf8');
    const nextAutoBlock = managerSource.split('    getNextAvatarFloatingGuideAutoRound() {')[1].split(
        '    getHomeAvatarFloatingGuideStartRound(options = {}) {',
        1
    )[0];
    const sharedCalculationBlock = stateSource.split('    function getNextAutoRound(stateValue, todayValue) {')[1].split(
        '    function markRoundOutcome(roundValue, outcome, options) {',
        1
    )[0];

    assert.match(nextAutoBlock, /getSevenDayTutorialStateApi\(\)\.getNextAutoRound\(state\)/);
    assert.match(sharedCalculationBlock, /if \(state\.manualResetRound\) \{[\s\S]*?return state\.manualResetRound;/);
    assert.doesNotMatch(sharedCalculationBlock, /state\.pendingRound/);
    assert.ok(
        sharedCalculationBlock.indexOf('if (state.manualResetRound)') < sharedCalculationBlock.indexOf('if (state.lastAutoShownDate === today)'),
        'manual resets should still override same-day auto reservation'
    );
});

test('avatar floating auto start does not mark auto-shown again after playback settles', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const maybeAutoBlock = managerSource.split('    async maybeStartAvatarFloatingGuideAutoRound(delayMs = 1200) {')[1].split(
        '    ensureTutorialSkipController() {',
        1
    )[0];

    assert.match(maybeAutoBlock, /this\.startAvatarFloatingGuideRound\(round, \{ source: 'auto' \}\)\.then\(\(result\) => \{/);
    assert.match(maybeAutoBlock, /if \(result === false\) \{[\s\S]*?avatar-floating-round-start-skipped/);
    assert.doesNotMatch(maybeAutoBlock, /markAvatarFloatingGuideRoundAutoShown\(round\)/);
});

test('tutorial destroy requests share the PC global overlay cleanup path', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const clearOverlayBlock = managerSource.split('    clearPcTutorialGlobalOverlay(reason = ')[1].split(
        '    requestTutorialEnd(reason = ',
        1
    )[0];
    const endRequestBlock = managerSource.split('    requestTutorialEnd(reason = ')[1].split(
        '    requestTutorialDestroy(reason = ',
        1
    )[0];
    const destroyRequestBlock = managerSource.split('    requestTutorialDestroy(reason = ')[1].split(
        '    requestAvatarFloatingGuideCooperativeEnd(reason = ',
        1
    )[0];
    const lifecycleCleanupBlock = managerSource.split('    clearAllTutorialLifecycles(reason = ')[1].split(
        '    normalizeTutorialEndRawReason(reason) {',
        1
    )[0];

    assert.match(clearOverlayBlock, /window\.nekoTutorialOverlay/);
    assert.match(clearOverlayBlock, /window\.nekoTutorialOverlay\.clear\(\{/);
    assert.match(clearOverlayBlock, /reason:\s*rawReason/);
    assert.match(clearOverlayBlock, /tutorialRunId:\s*tutorialRunId/);
    assert.match(clearOverlayBlock, /yuiGuidePcOverlayRunId/);
    assert.match(endRequestBlock, /this\.setTutorialEndReason\(reason\);[\s\S]*this\.clearAllTutorialLifecycles\(reason\);/);
    assert.doesNotMatch(endRequestBlock, /this\.clearPcTutorialGlobalOverlay\(reason\);/);
    assert.match(endRequestBlock, /return this\.onTutorialEnd\(\);/);
    assert.doesNotMatch(endRequestBlock, /this\.driver|waitForTeardown/);
    assert.match(destroyRequestBlock, /return this\.requestTutorialEnd\(reason\);/);
    assert.match(lifecycleCleanupBlock, /this\.clearPcTutorialGlobalOverlay\(rawReason\);/);
});

test('PC global overlay cleanup clears the stored run id before the next tutorial run', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const clearOverlayBlock = managerSource.split('    clearPcTutorialGlobalOverlay(reason = ')[1].split(
        '    requestTutorialEnd(reason = ',
        1
    )[0];

    assert.match(clearOverlayBlock, /window\.localStorage\.removeItem\('yuiGuidePcOverlayRunId'\)/);
});

test('PC global overlay cleanup notifies external chat windows to stop overlay relays', () => {
    const managerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/universal-manager.js'), 'utf8');
    const appInterpageSource = readInterpageContractSource();
    const clearOverlayBlock = managerSource.split('    clearPcTutorialGlobalOverlay(reason = ')[1].split(
        '    requestTutorialEnd(reason = ',
        1
    )[0];
    const externalCleanupBlock = sliceBetween(
        appInterpageSource,
        'function clearYuiGuidePcOverlayBridgeState(reason, tutorialRunId) {',
        'getYuiGuideChatTargetShape = getYuiGuideChatTargetShape;'
    );

    assert.match(clearOverlayBlock, /const lifecycleEndedMessage = \{/);
    assert.match(clearOverlayBlock, /window\.nekoTutorialOverlay\.relayToChat\(lifecycleEndedMessage\)/);
    assert.match(clearOverlayBlock, /window\.nekoTutorialOverlay\.relayToPet\(lifecycleEndedMessage\)/);
    assert.match(clearOverlayBlock, /window\.appInterpage\.nekoBroadcastChannel\.postMessage\(lifecycleEndedMessage\)/);
    assert.match(clearOverlayBlock, /action:\s*'yui_guide_tutorial_lifecycle_ended'/);
    const lifecycleMessageBlock = clearOverlayBlock.split('const lifecycleEndedMessage = {')[1].split('};', 1)[0];
    assert.match(lifecycleMessageBlock, /tutorialRunId:\s*tutorialRunId/);
    assert.match(appInterpageSource, /if \(message\.tutorialRunId && message\.action !== ['"]yui_guide_tutorial_lifecycle_ended['"]\) \{/);
    assert.match(appInterpageSource, /function getYuiGuideScreenCoordinateBounds\(metrics\) \{/);
    assert.match(appInterpageSource, /metrics\.coordinateSpace === ['"]screen-dip['"][\s\S]*metrics\.renderBounds/);
    assert.match(appInterpageSource, /return metrics && \(metrics\.bounds \|\| metrics\.contentBounds\) \|\| \{ x: 0, y: 0 \};/);
    assert.match(externalCleanupBlock, /yuiGuidePcOverlayActive = false;/);
    assert.match(externalCleanupBlock, /yuiGuidePcOverlayReady = false;/);
    assert.match(externalCleanupBlock, /(?:var|const) endedRunId = typeof tutorialRunId === ['"]string['"] && tutorialRunId/);
    assert.doesNotMatch(externalCleanupBlock, /getExistingYuiGuidePcOverlayRunId\(\)/);
    assert.match(externalCleanupBlock, /yuiGuidePcOverlayRunIdOverride = ['"]['"];/);
    assert.match(externalCleanupBlock, /yuiGuidePcOverlaySpotlights = \[\];/);
    assert.match(externalCleanupBlock, /yuiGuidePcOverlayCursor = null;/);
    assert.match(externalCleanupBlock, /clearYuiGuideChatPcSpotlightRects\(\);/);
    assert.match(externalCleanupBlock, /window\.localStorage\.removeItem\(['"]yuiGuidePcOverlayRunId['"]\)/);
    const removeRunIdMatch = /window\.localStorage\.removeItem\(['"]yuiGuidePcOverlayRunId['"]\);/.exec(externalCleanupBlock);
    const clearSpotlightMatch = /applyYuiGuideChatSpotlight\(['"]['"],/.exec(externalCleanupBlock);
    assert.ok(removeRunIdMatch && clearSpotlightMatch, 'expected runId removal and spotlight clear calls');
    assert.ok(
        removeRunIdMatch.index < clearSpotlightMatch.index,
        'external chat cleanup should forget the ended run before clearing through the bridge'
    );
    assert.match(externalCleanupBlock, /yuiGuideChatCursorRequestToken \+= 1;/);
    assert.doesNotMatch(appInterpageSource, /yuiGuideCompactToolWheelRotateRetryToken|yuiGuideChatCursorArcRequestToken/);
    assert.match(externalCleanupBlock, /applyYuiGuideChatSpotlight\(['"]['"], \{[\s\S]*pcOverlayRunId: endedRunId/);
    assert.match(externalCleanupBlock, /applyYuiGuideChatCursor\(['"]['"], \{[\s\S]*pcOverlayRunId: endedRunId/);
    assert.match(externalCleanupBlock, /allowCreatePcOverlayRun: false/);
    assert.match(externalCleanupBlock, /skipPcOverlayBegin: true/);
    assert.doesNotMatch(externalCleanupBlock, /relayYuiGuideChatCommand\(\{\s*action: ['"]yui_guide_set_chat_cursor['"]/);
    assert.match(externalCleanupBlock, /tutorialRunId: endedRunId/);
    for (const cleanup of [clearOverlayBlock, externalCleanupBlock]) {
        assert.doesNotMatch(cleanup, /clear(?:\?\.)?\(\{ reason: rawReason \}\)/);
    }
    assert.match(appInterpageSource, /case ['"]yui_guide_tutorial_lifecycle_ended['"]:/);
});

test('external chat ignores stale guide commands after lifecycle ended', () => {
    const appInterpageSource = readInterpageContractSource();
    const relayHandlerBlock = sliceBetween(
        appInterpageSource,
        'function handleYuiGuideRelayedMessage(message) {',
        'function handleYuiGuideRelayedCustomEvent('
    );
    const clearStateBlock = sliceBetween(
        appInterpageSource,
        'function clearYuiGuidePcOverlayBridgeState(reason, tutorialRunId) {',
        'getYuiGuideChatTargetShape = getYuiGuideChatTargetShape;'
    );
    const sendPatchBlock = sliceBetween(
        appInterpageSource,
        'function sendYuiGuidePcOverlayPatch(patch, retried, options) {',
        'function setYuiGuidePcOverlaySkipControl('
    );
    const getRunIdBlock = sliceBetween(
        appInterpageSource,
        'function getYuiGuidePcOverlayRunId() {',
        'function getExistingYuiGuidePcOverlayRunId() {'
    );
    const getExistingRunIdBlock = sliceBetween(
        appInterpageSource,
        'function getExistingYuiGuidePcOverlayRunId() {',
        'function isYuiGuidePcOverlayRunEnded(runId) {'
    );
    const readStoredRunIdBlock = sliceBetween(
        appInterpageSource,
        'function readStoredYuiGuidePcOverlayRunId() {',
        'function syncYuiGuidePcOverlayRunIdFromStorage() {'
    );
    const rememberRunIdBlock = sliceBetween(
        appInterpageSource,
        'function rememberYuiGuidePcOverlayRunId(runId) {',
        'function getYuiGuidePcOverlayRunIdFromMessage(message) {'
    );
    const cursorRelayBlock = sliceBetween(
        appInterpageSource,
        'function applyYuiGuideChatCursorRelay(message) {',
        'yuiGuideInterpageResources.addEventListener(window, '
    );
    const broadcastStaleGuardBlock = sliceBetween(
        appInterpageSource,
        /handleNekoBroadcastMessage = async function\s*\(event\) \{/,
        'switch (event.data.action) {'
    );
    const lifecycleBlock = sliceBetween(
        appInterpageSource,
        'function isYuiGuideLifecycleStartAction(action) {',
        'function resetYuiGuidePcOverlayRunForRetry() {'
    );
    const staleResultBlock = sliceBetween(
        appInterpageSource,
        'function handleYuiGuidePcOverlayStaleResult(',
        'function resolveYuiGuidePcOverlayRunIdForSend('
    );

    assert.match(appInterpageSource, /yuiGuidePcOverlayEndedRunId = ['"]['"];/);
    assert.match(appInterpageSource, /(?:var|let) yuiGuidePcOverlayLifecycleEpoch = 0;/);
    assert.match(appInterpageSource, /yuiGuidePcOverlayLifecycleClosed = false;/);
    assert.match(appInterpageSource, /(?:var|let) yuiGuidePcOverlayLifecycleRunId = ['"]['"];/);
    assert.match(appInterpageSource, /function isYuiGuidePcOverlayRunEnded\(runId\) \{/);
    assert.match(appInterpageSource, /function isYuiGuideLifecycleScopedAction\(action\) \{/);
    assert.match(lifecycleBlock, /function openYuiGuidePcOverlayLifecycle\(message\) \{/);
    assert.match(lifecycleBlock, /runId && isYuiGuidePcOverlayRunEnded\(runId\)/);
    assert.match(lifecycleBlock, /yuiGuidePcOverlayLifecycleClosed && !runId/);
    assert.match(lifecycleBlock, /yuiGuidePcOverlayLifecycleEpoch === 0/);
    assert.match(lifecycleBlock, /runId && runId !== yuiGuidePcOverlayLifecycleRunId/);
    assert.match(lifecycleBlock, /function closeYuiGuidePcOverlayLifecycle\(\) \{[\s\S]*yuiGuidePcOverlayLifecycleEpoch \+= 1;[\s\S]*yuiGuidePcOverlayLifecycleClosed = true;/);
    assert.match(lifecycleBlock, /function isYuiGuideMessageForCurrentLifecycle\(message\) \{[\s\S]*runId === yuiGuidePcOverlayLifecycleRunId;/);
    assert.match(lifecycleBlock, /message\.action !== ['"]yui_guide_tutorial_lifecycle_ended['"]/);
    assert.match(appInterpageSource, /case ['"]yui_guide_set_chat_input_locked['"]:/);
    assert.match(appInterpageSource, /case ['"]yui_guide_set_chat_spotlight['"]:/);
    assert.match(appInterpageSource, /case ['"]yui_guide_set_chat_cursor['"]:/);
    assert.match(clearStateBlock, /yuiGuidePcOverlayEndedRunId = endedRunId;/);
    assert.match(clearStateBlock, /closeYuiGuidePcOverlayLifecycle\(\);/);
    assert.match(getRunIdBlock, /isYuiGuidePcOverlayRunEnded\(yuiGuidePcOverlayRunIdOverride\)/);
    assert.match(appInterpageSource, /function readStoredYuiGuidePcOverlayRunId\(\) \{/);
    assert.match(appInterpageSource, /function syncYuiGuidePcOverlayRunIdFromStorage\(\) \{/);
    assert.match(readStoredRunIdBlock, /window\.localStorage\.getItem\(['"]yuiGuidePcOverlayRunId['"]\)/);
    assert.match(readStoredRunIdBlock, /isYuiGuidePcOverlayRunEnded\(storedRunId\)[\s\S]*window\.localStorage\.removeItem\(['"]yuiGuidePcOverlayRunId['"]\)/);
    assert.match(getRunIdBlock, /(?:var|const) storedRunId = readStoredYuiGuidePcOverlayRunId\(\);/);
    assert.match(getRunIdBlock, /storedRunId !== yuiGuidePcOverlayRunIdOverride[\s\S]*yuiGuidePcOverlayActive = false/);
    assert.match(getExistingRunIdBlock, /(?:var|const) storedRunId = readStoredYuiGuidePcOverlayRunId\(\);/);
    assert.match(rememberRunIdBlock, /isYuiGuidePcOverlayRunEnded\(normalizedRunId\)[\s\S]*window\.localStorage\.removeItem\(['"]yuiGuidePcOverlayRunId['"]\)/);
    assert.match(rememberRunIdBlock, /(?:var|const) storedRunId = readStoredYuiGuidePcOverlayRunId\(\);/);
    assert.match(rememberRunIdBlock, /storedRunId !== normalizedRunId[\s\S]*return storedRunId/);
    assert.match(relayHandlerBlock, /isYuiGuideLifecycleScopedAction\(message\.action\)/);
    assert.match(relayHandlerBlock, /yuiGuidePcOverlayLifecycleClosed[\s\S]*isYuiGuideLifecycleScopedAction\(message\.action\)[\s\S]*return true;/);
    assert.match(relayHandlerBlock, /if \(!isYuiGuideMessageForCurrentLifecycle\(message\)\) \{\s*return true;/);
    assert.match(relayHandlerBlock, /isYuiGuidePcOverlayRunEnded\(message\.tutorialRunId\)/);
    assert.match(relayHandlerBlock, /clearYuiGuidePcOverlayBridgeState\(['"]stale-after-lifecycle-ended['"], message\.tutorialRunId \|\| ['"]['"]\);/);
    assert.match(relayHandlerBlock, /return true;\s*\}\s*if \(message\.tutorialRunId && message\.action !== ['"]yui_guide_tutorial_lifecycle_ended['"]\) \{/);
    assert.match(sendPatchBlock, /if \(!host \|\| yuiGuidePcOverlayLifecycleClosed\) \{/);
    assert.match(sendPatchBlock, /(?:var|const) sendLifecycleEpoch = yuiGuidePcOverlayLifecycleEpoch;/);
    assert.match(sendPatchBlock, /sendLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch/);
    assert.match(sendPatchBlock, /if \(isYuiGuidePcOverlayRunEnded\(sendOptions\.tutorialRunId\)\) \{/);
    assert.match(sendPatchBlock, /resolveYuiGuidePcOverlayRunIdForSend\(/);
    assert.match(sendPatchBlock, /if \(!runId \|\| isYuiGuidePcOverlayRunEnded\(runId\)\) \{/);
    assert.match(cursorRelayBlock, /if \(yuiGuidePcOverlayLifecycleClosed\) \{/);
    assert.match(cursorRelayBlock, /if \(isYuiGuidePcOverlayRunEnded\(message\.tutorialRunId\)\) \{/);
    assert.match(cursorRelayBlock, /if \(!isYuiGuideMessageForCurrentLifecycle\(message\)\) \{/);
    assert.match(appInterpageSource, /nekoBroadcastChannel\.onmessage = handleNekoBroadcastMessage;/);
    assert.match(broadcastStaleGuardBlock, /isYuiGuideLifecycleScopedAction\(message\.action\)/);
    assert.match(broadcastStaleGuardBlock, /yuiGuidePcOverlayLifecycleClosed[\s\S]*isYuiGuideLifecycleScopedAction\(message\.action\)[\s\S]*return;/);
    assert.match(broadcastStaleGuardBlock, /if \(!isYuiGuideMessageForCurrentLifecycle\(message\)\) \{\s*return;/);
    assert.match(broadcastStaleGuardBlock, /isYuiGuidePcOverlayRunEnded\(message\.tutorialRunId\)/);
    assert.match(broadcastStaleGuardBlock, /clearYuiGuidePcOverlayBridgeState\(['"]stale-after-lifecycle-ended['"], message\.tutorialRunId \|\| ['"]['"]\);/);
    assert.match(broadcastStaleGuardBlock, /return;/);
    assert.match(staleResultBlock, /attemptedLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch/);
});

test('external chat reuses tutorial PC overlay run id for capsule spotlight and cursor patches', () => {
    const appInterpageSource = readInterpageContractSource();
    const normalizeBridgeBlock = sliceBetween(
        appInterpageSource,
        /function normalizeYuiGuideBridgeMessage\(/,
        'function postYuiGuideMessageToChat'
    );
    const relayHandlerBlock = sliceBetween(
        appInterpageSource,
        'function handleYuiGuideRelayedMessage(message) {',
        'function handleYuiGuideRelayedCustomEvent'
    );
    const broadcastHandlerBlock = sliceBetween(
        appInterpageSource,
        /case ['"]handoff_sent['"]:/,
        /case ['"]yui_guide_set_avatar_tool_menu_open['"]:/
    );
    const cursorRelayBlock = sliceBetween(
        appInterpageSource,
        'function applyYuiGuideChatCursorRelay(message) {',
        'yuiGuideInterpageResources.addEventListener(window, '
    );
    const cursorPatchBlock = sliceBetween(
        appInterpageSource,
        'function moveYuiGuideChatCursor(kind, point, options) {',
        'function applyYuiGuideChatCursor(kind, options) {'
    ) + sliceBetween(
        appInterpageSource,
        'function applyYuiGuideChatCursor(kind, options) {',
        'function applyYuiGuideChatCursorDrag(kind, options) {'
    );
    const spotlightBlock = sliceBetween(
        appInterpageSource,
        'function applyYuiGuideChatSpotlight(kind, options) {',
        'function applyYuiGuideChatCursorRelay(message) {'
    );
    const spotlightUpdateBlock = sliceBetween(
        appInterpageSource,
        'function updateYuiGuideChatSpotlight(kind, pcOverlayRunId) {',
        'function applyYuiGuideChatSpotlight(kind, options) {'
    );

    assert.match(normalizeBridgeBlock, /resolveCanonicalYuiGuideBridgeRunId\(message\)/);
    assert.match(normalizeBridgeBlock, /message\.tutorialRunId = canonicalRunId;/);
    assert.match(normalizeBridgeBlock, /message\.pcOverlayRunId = canonicalRunId;/);
    assert.doesNotMatch(normalizeBridgeBlock, /getYuiGuidePcOverlayRunId\(\)/);
    assert.match(appInterpageSource, /function rememberYuiGuidePcOverlayRunId\(runId\) \{/);
    assert.match(appInterpageSource, /function resolveCanonicalYuiGuideBridgeRunId\(message\) \{/);
    assert.match(appInterpageSource, /(?:var|const) tutorialRunId = message && typeof message\.tutorialRunId === ['"]string['"]/);
    assert.match(appInterpageSource, /return rememberYuiGuidePcOverlayRunId\(tutorialRunId\);/);
    assert.match(appInterpageSource, /(?:var|const) existingRunId = getExistingYuiGuidePcOverlayRunId\(\);/);
    assert.match(appInterpageSource, /return rememberYuiGuidePcOverlayRunId\(existingRunId\);/);
    assert.match(appInterpageSource, /(?:var|const) pcOverlayRunId = message && typeof message\.pcOverlayRunId === ['"]string['"]/);
    assert.match(appInterpageSource, /return rememberYuiGuidePcOverlayRunId\(pcOverlayRunId\);/);
    assert.match(appInterpageSource, /function resolveYuiGuidePcOverlayRunIdForSend\(requestedRunId, allowCreateRun\) \{/);
    assert.match(appInterpageSource, /storedRunId && storedRunId !== normalizedRequestedRunId/);
    assert.match(appInterpageSource, /function getYuiGuidePcOverlayRunIdFromMessage\(message\) \{/);
    assert.match(relayHandlerBlock, /rememberYuiGuidePcOverlayRunId\(message\.tutorialRunId\)/);
    assert.match(relayHandlerBlock, /pcOverlayRunId: getYuiGuidePcOverlayRunIdFromMessage\(message\)/);
    assert.match(relayHandlerBlock, /scheduleYuiGuideChatInputSpotlightRetry\(message\.kind \|\| ['"]['"], getYuiGuidePcOverlayRunIdFromMessage\(message\)\)/);
    assert.match(broadcastHandlerBlock, /(?:var|const) cursorRunId = getYuiGuidePcOverlayRunIdFromMessage\(event\.data\);/);
    assert.match(broadcastHandlerBlock, /pcOverlayRunId: cursorRunId/);
    assert.match(broadcastHandlerBlock, /(?:var|const) spotlightRunId = getYuiGuidePcOverlayRunIdFromMessage\(event\.data\);/);
    assert.match(broadcastHandlerBlock, /pcOverlayRunId: spotlightRunId/);
    assert.match(broadcastHandlerBlock, /scheduleYuiGuideChatInputSpotlightRetry\(event\.data\.kind \|\| ['"]['"], spotlightRunId\)/);
    assert.match(cursorRelayBlock, /pcOverlayRunId: message\.pcOverlayRunId \|\| getYuiGuidePcOverlayRunIdFromMessage\(message\)/);
    assert.match(cursorPatchBlock, /tutorialRunId: normalizedOptions\.pcOverlayRunId/);
    assert.match(spotlightBlock, /yuiGuideChatSpotlightPcOverlayRunId = pcOverlayRunId;/);
    assert.match(spotlightBlock, /ensureYuiGuideChatSpotlightTracking\(pcOverlayRunId\)/);
    assert.match(spotlightBlock, /updateYuiGuideChatSpotlight\(yuiGuideChatSpotlightKind, pcOverlayRunId\)/);
    assert.match(spotlightUpdateBlock, /tutorialRunId: pcOverlayRunId \|\| yuiGuideChatSpotlightPcOverlayRunId/);
    assert.match(spotlightUpdateBlock, /sendYuiGuidePcOverlayPatch\(\{ spotlights: pcRects \}, false, patchOptions\)/);
});

test('PC overlay bridges rotate stale run ids and replay current state', () => {
    const appInterpageSource = readInterpageContractSource();
    const overlaySource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/overlay.js'), 'utf8');
    const externalBridgeBlock = sliceBetween(
        appInterpageSource,
        'function resetYuiGuidePcOverlayRunForRetry() {',
        'getYuiGuideChatSpotlightElement = getYuiGuideChatSpotlightElement;'
    );
    const mainBridgeBlock = overlaySource.split('    function createPcOverlayBridge(doc) {')[1].split(
        '    const OverlayRendererClass = window.TutorialOverlayRenderer;',
        1
    )[0];

    assert.match(externalBridgeBlock, /window\.localStorage\.removeItem\(['"]yuiGuidePcOverlayRunId['"]\)/);
    assert.match(appInterpageSource, /function getExistingYuiGuidePcOverlayRunId\(\) \{/);
    assert.match(
        externalBridgeBlock,
        /function handleYuiGuidePcOverlayStaleResult\(\s*result,\s*patch,\s*attemptedRunId,\s*retried,\s*attemptedLifecycleEpoch,\s*attemptedSequence\s*\)/
    );
    assert.match(externalBridgeBlock, /(?:var|const) isStaleResponse = result\.stale === true;/);
    assert.match(externalBridgeBlock, /(?:var|const) attemptedCurrentRun = !!\(attemptedRunId && attemptedRunId === yuiGuidePcOverlayRunIdOverride\);/);
    assert.match(externalBridgeBlock, /(?:var|const) attemptedChatOwnedRun = isYuiGuideChatOwnedPcOverlayRunId\(attemptedRunId\);/);
    assert.match(externalBridgeBlock, /(?:var|const) storedCanonicalRunId = readStoredYuiGuidePcOverlayRunId\(\);/);
    assert.match(externalBridgeBlock, /(?:var|const) attemptedCanonicalRun = !!\(/);
    assert.match(
        externalBridgeBlock,
        /if \(attemptedCanonicalRun\) \{[\s\S]*if \(syncYuiGuidePcOverlayRunIdFromStorage\(\)\) \{[\s\S]*sendYuiGuidePcOverlayPatch\(patch \|\| \{\}, retryCount \+ 1\);[\s\S]*return;[\s\S]*\}\s*\} else if \(!attemptedCurrentRun \|\| !attemptedChatOwnedRun\) \{/
    );
    assert.match(appInterpageSource, /function isYuiGuideChatOwnedPcOverlayRunId\(runId\) \{/);
    assert.doesNotMatch(externalBridgeBlock, /if \(attemptedCanonicalRun\) \{[\s\S]*syncYuiGuidePcOverlayRunIdFromStorage\(\);[\s\S]*return;[\s\S]*\}\s*if \(!attemptedCurrentRun \|\| !attemptedChatOwnedRun\) \{/);
    assert.match(externalBridgeBlock, /syncYuiGuidePcOverlayRunIdFromStorage\(\)[\s\S]*sendYuiGuidePcOverlayPatch\(patch \|\| \{\}, retryCount \+ 1\)/);
    assert.match(externalBridgeBlock, /resetYuiGuidePcOverlayRunForRetry\(\);[\s\S]*sendYuiGuidePcOverlayPatch\(patch \|\| \{\}, retryCount \+ 1\)/);
    assert.match(externalBridgeBlock, /function resolveYuiGuidePcOverlayRunIdForSend\(requestedRunId, allowCreateRun\)/);
    assert.match(externalBridgeBlock, /function sendYuiGuidePcOverlayPatch\(patch, retried, options\)/);
    assert.match(externalBridgeBlock, /resolveYuiGuidePcOverlayRunIdForSend\(/);
    assert.match(externalBridgeBlock, /sendOptions\.skipBegin !== true/);
    assert.match(externalBridgeBlock, /result && result\.stale === true/);

    assert.match(mainBridgeBlock, /const readStoredRunId = \(\) => \{/);
    assert.match(mainBridgeBlock, /const rotateRunId = \(\) => \{/);
    assert.match(mainBridgeBlock, /const adoptRunId = \(nextRunId\) => \{/);
    assert.match(mainBridgeBlock, /const syncRunIdFromStorage = \(\) => adoptRunId\(readStoredRunId\(\)\);/);
    assert.match(mainBridgeBlock, /const handleStaleResult = \(result, patch, force, retried, attemptedRunId, attemptedSequence\) => \{/);
    assert.match(mainBridgeBlock, /result\.stale !== true/);
    assert.match(mainBridgeBlock, /if \(syncRunIdFromStorage\(\)\) \{[\s\S]*send\(patch, force, retryCount \+ 1\)/);
    assert.match(mainBridgeBlock, /rotateRunId\(\);[\s\S]*send\(patch, force, retryCount \+ 1\)/);
    assert.match(mainBridgeBlock, /const send = \(patch, force, retried\) => \{/);
    assert.match(mainBridgeBlock, /const send = \(patch, force, retried\) => \{[\s\S]*syncRunIdFromStorage\(\);[\s\S]*completeStateStore\.applyPatch/);
    assert.match(mainBridgeBlock, /result && result\.stale === true/);
    assert.match(mainBridgeBlock, /const handleCursorOnlyStaleResult = \(result, cursor, retried, attemptedRunId, attemptedSequence\) => \{/);
    assert.match(mainBridgeBlock, /if \(syncRunIdFromStorage\(\)\) \{[\s\S]*sendCursorOnly\(cursor, retryCount \+ 1\)/);
    assert.match(mainBridgeBlock, /rotateRunId\(\);[\s\S]*sendCursorOnly\(cursor, retryCount \+ 1\)/);
    assert.match(mainBridgeBlock, /const sendCursorOnly = \(cursor, retried\) => \{/);
    assert.match(mainBridgeBlock, /const sendCursorOnly = \(cursor, retried\) => \{[\s\S]*syncRunIdFromStorage\(\);[\s\S]*completeStateStore\.applyPatch\(\{ cursor: cursor \}\)/);
    assert.match(mainBridgeBlock, /const payload = completeStateStore\.applyPatch\(\{ cursor: cursor \}\);/);
    assert.doesNotMatch(mainBridgeBlock, /const payload = \{ cursor: cursor \};/);
    assert.match(mainBridgeBlock, /handleCursorOnlyStaleResult\(result, cursor, retryCount, updateRunId, updateSequence\)/);
});

test('director wraps the legacy ghost cursor with GhostCursorController facade', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const visualControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/controllers.js'), 'utf8');
    const ghostCursorControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/ghost-cursor-controller.js'), 'utf8');
    const constructorBlock = source.split('    class YuiGuideDirector {')[1].split(
        '            this.latestExternalizedChatCursorMoveSceneId =',
        1
    )[0];

    assert.match(ghostCursorControllerSource, /class GhostCursorController/);
    assert.match(ghostCursorControllerSource, /class YuiGuideGhostCursor/);
    assert.match(visualControllerSource, /ghostCursorControllerApi\.GhostCursorController/);
    assert.match(visualControllerSource, /ghostCursorControllerApi\.YuiGuideGhostCursor/);
    assert.doesNotMatch(source, /    class YuiGuideGhostCursor \{/);
    assert.match(constructorBlock, /this\.targetGeometryRegistry = createYuiGuideTargetGeometryRegistry\(\);/);
    assert.match(constructorBlock, /this\.cursor = new TutorialVisualControllers\.GhostCursorController\(new TutorialVisualControllers\.YuiGuideGhostCursor\(this\.overlay\),\s*\{\s*registry: this\.targetGeometryRegistry\s*\}\);/);
    for (const methodName of [
        'showAt',
        'moveToPoint',
        'moveToRect',
        'click',
        'wobble',
        'hide',
        'runPauseAwareEllipse'
    ]) {
        assert.doesNotMatch(ghostCursorControllerSource, new RegExp('this\\.legacyCursor\\.' + methodName + '\\s*\\('));
    }
    assert.match(ghostCursorControllerSource, /cancel\(.*\) \{[\s\S]*typeof this\.legacyCursor\.cancel !== 'function'[\s\S]*this\.legacyCursor\.cancel/);
    assert.match(ghostCursorControllerSource, /pause\(.*\) \{[\s\S]*typeof this\.legacyCursor\.pause !== 'function'[\s\S]*this\.legacyCursor\.pause/);
    assert.doesNotMatch(ghostCursorControllerSource, /pause\(.*\) \{[\s\S]*this\.legacyCursor\.cancel/);
    assert.match(ghostCursorControllerSource, /resume\(.*\) \{[\s\S]*typeof this\.legacyCursor\.resume !== 'function'[\s\S]*this\.legacyCursor\.resume/);
});

test('spotlight facade exposes pause and resume hooks for pause coordination', () => {
    const visualControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/controllers.js'), 'utf8');
    const spotlightControllerSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/visual/spotlight-controller.js'), 'utf8');

    assert.match(spotlightControllerSource, /class SpotlightController/);
    assert.match(visualControllerSource, /spotlightControllerApi\.SpotlightController/);
    assert.match(spotlightControllerSource, /pause\(\) \{[\s\S]*typeof this\.highlightController\.pause !== 'function'[\s\S]*this\.highlightController\.pause\(\)/);
    assert.match(spotlightControllerSource, /resume\(\) \{[\s\S]*typeof this\.highlightController\.resume !== 'function'[\s\S]*this\.highlightController\.resume\(\)/);
    assert.doesNotMatch(spotlightControllerSource, /call\(methodName/);
});

test('director consumes phase two target registry and chat adapter boundaries', () => {
    const source = readDirectorSource(path.join(repoRoot, 'static'));
    const constructorBlock = source.split('    class YuiGuideDirector {')[1].split(
        '            this.latestExternalizedChatCursorMoveSceneId =',
        1
    )[0];
    const postTakeoverConstructorBlock = source.split('            this.interactionTakeover = window.TutorialInteractionTakeover')[1].split(
        '            if (this.interactionTakeover && typeof this.interactionTakeover.enableFaceForwardLock',
        1
    )[0];
    const externalKindBlock = source.split('        getExternalizedChatTargetKind(targetKey, scene) {')[1].split(
        '        getExternalizedChatSpotlightKind',
        1
    )[0];
    const externalCursorKindBlock = source.split('        getExternalizedChatCursorTargetKind(scene) {')[1].split(
        '        getExternalizedChatCursorEffect',
        1
    )[0];
    const avatarSelectorBlock = source.split('        resolveAvatarFloatingSelector(selector) {')[1].split(
        '        getMiniGameChoiceTargets',
        1
    )[0];
    const inputLockBlock = source.split('        setGuideChatInputLocked(locked, reason) {')[1].split(
        '        setAvatarFloatingGuideTutorialMode',
        1
    )[0];
    const avatarMenuBlock = source.split('        setChatAvatarToolMenuOpen(open, reason) {')[1].split(
        '        clickChatAvatarToolButton',
        1
    )[0];
    const drawerBlock = source.split('        setCompactToolDrawerOpen(open, reason) {')[1].split(
        '        setCompactHistoryOpen(open, reason) {',
        1
    )[0];
    const historyBlock = source.split('        setCompactHistoryOpen(open, reason) {')[1].split(
        '        getExternalizedChatTargetKind',
        1
    )[0];

    assert.match(source, /createYuiGuideTargetGeometryRegistry\(\)/);
    assert.match(source, /createYuiGuideChatWindowAdapter\(options\)/);
    assert.match(constructorBlock, /this\.targetGeometryRegistry = createYuiGuideTargetGeometryRegistry\(\);/);
    assert.match(postTakeoverConstructorBlock, /this\.chatWindowAdapter = createYuiGuideChatWindowAdapter\(\{/);
    assert.match(externalKindBlock, /const registeredKind = this\.spotlightController\.getExternalKind\(targetKey\);/);
    assert.match(externalKindBlock, /if \(registeredKind\) \{\s*return registeredKind;\s*\}/);
    assert.match(externalCursorKindBlock, /this\.cursor\.getExternalKind\(this\.getAvatarFloatingCursorTargetKey\(scene\)\)/);
    assert.doesNotMatch(externalKindBlock, /if \(targetKey === 'chat-capsule-input'\) \{\s*return 'capsule-input';\s*\}/);
    assert.match(source, /resolveRegisteredAvatarFloatingSelector\(selector\) \{/);
    assert.match(avatarSelectorBlock, /const registeredTarget = this\.resolveRegisteredAvatarFloatingSelector\(selector\);/);
    assert.match(source, /this\.spotlightController\.getLocalSelectors\(selector\)/);
    assert.match(inputLockBlock, /this\.chatWindowAdapter\.lockInput\(isLocked,\s*lockReason\)/);
    assert.doesNotMatch(inputLockBlock, /window\.reactChatWindowHost/);
    assert.match(avatarMenuBlock, /const desiredOpen = open === true;/);
    assert.match(avatarMenuBlock, /this\.chatWindowAdapter\.setAvatarToolMenuOpen\(desiredOpen,\s*actionReason\)/);
    assert.match(avatarMenuBlock, /this\.interactionTakeover\.setExternalizedChatAvatarToolMenuOpen\(desiredOpen,\s*actionReason\)/);
    assert.match(avatarMenuBlock, /reactHost\.setAvatarToolMenuOpen\(desiredOpen,\s*actionReason\)/);
    assert.match(drawerBlock, /const desiredOpen = open === true;/);
    assert.match(drawerBlock, /this\.chatWindowAdapter\?\.setCompactToolDrawerOpen\s*\?\? this\.chatWindowAdapter\?\.setCompactToolFanOpen/);
    assert.match(drawerBlock, /command\?\.call\(this\.chatWindowAdapter, desiredOpen, actionReason\)/);
    assert.match(drawerBlock, /this\.interactionTakeover\?\.setExternalizedChatCompactToolDrawerOpen\s*\?\? this\.interactionTakeover\?\.setExternalizedChatCompactToolFanOpen/);
    assert.match(drawerBlock, /send\.call\(this\.interactionTakeover, desiredOpen, actionReason\)/);
    assert.match(drawerBlock, /this\.resolveAvatarFloatingSelector\('chat-tool-toggle'\)/);
    assert.doesNotMatch(source, /rotateCompactToolWheelForGuide|setCompactToolWheelIndexForGuide/);
    assert.doesNotMatch(drawerBlock, /window\.reactChatWindowHost/);
    assert.match(historyBlock, /this\.chatWindowAdapter\.setCompactHistoryOpen\(desiredOpen,\s*actionReason\)/);
    assert.match(historyBlock, /this\.interactionTakeover\.setExternalizedChatCompactHistoryOpen\(desiredOpen,\s*actionReason\)/);
    assert.match(historyBlock, /this\.resolveAvatarFloatingSelector\('chat-history-handle'\)/);
});

test('skip controller uses scoped resources with a fallback cleanup path', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/skip-controller.js'), 'utf8');

    assert.match(source, /createScopedTutorialResources/);
    assert.match(source, /this\.currentResources\.destroy\(\)/);
    assert.match(source, /button\.removeEventListener\('pointerdown', handleSkipRequest\)/);
    assert.match(source, /applySafeAreaVariables: function \(options\)/);
    assert.match(source, /portalId = normalizedOptions\.portalId \|\| 'neko-tutorial-fixed-ui-root'/);
    assert.match(source, /document\.documentElement\.appendChild\(portal\)/);
    assert.match(source, /--neko-tutorial-visible-safe-area-top/);
    assert.match(source, /getNiriPetVisibleTopSafeInset\(\)/);
    assert.match(source, /getNiriFixedUiMinimumTopInset\(\)/);
    assert.match(source, /hasNiriFixedUiEvidence\(metrics\)/);
});

test('skip controller treats niri crop evidence as a top work-area safe inset', () => {
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/skip-controller.js'), 'utf8');

    function createController(metrics, screenOverrides = {}) {
        const rootStyle = {
            values: new Map(),
            getPropertyValue(name) {
                return this.values.get(name) || '';
            },
            setProperty(name, value) {
                this.values.set(name, value);
            }
        };
        const document = {
            documentElement: { style: rootStyle },
            getElementById() { return null; },
            createElement() {
                return {
                    style: {},
                    setAttribute() {},
                    removeAttribute() {},
                    addEventListener() {},
                    removeEventListener() {},
                    remove() {}
                };
            },
            head: { appendChild() {} },
            body: { appendChild() {} }
        };
        const context = {
            window: {
                screen: Object.assign({ availTop: 46 }, screenOverrides.screen || {}),
                screenY: Object.prototype.hasOwnProperty.call(screenOverrides, 'screenY')
                    ? screenOverrides.screenY
                    : 46,
                getComputedStyle() {
                    return { getPropertyValue: () => '' };
                },
                addEventListener() {},
                removeEventListener() {},
                setTimeout(callback) {
                    if (typeof callback === 'function') callback();
                    return 1;
                },
                clearTimeout() {}
            },
            document,
            console
        };
        if (metrics) {
            context.window.nekoTutorialOverlay = {
                getWindowMetricsSync() {
                    return metrics;
                }
            };
        }
        vm.runInNewContext(source, context);
        return context.window.TutorialSkipController.createController({ document });
    }

    const cropController = createController({
        niriPetPhysicalCrop: true,
        niriPetPhysicalCropBounds: { x: 0, y: 46, width: 1920, height: 1034 },
        niriPetPhysicalCropVirtualBounds: { x: 0, y: 0, width: 1920, height: 1080 }
    });
    const cropUnderWorkAreaController = createController({
        niriPetPhysicalCrop: true,
        niriPetPhysicalCropBounds: { x: 0, y: 46, width: 1920, height: 1034 },
        niriPetPhysicalCropVirtualBounds: { x: 0, y: 0, width: 1920, height: 1080 },
        desktopWorkAreaTopInset: 14
    });
    const workAreaController = createController({
        desktopWorkAreaTopInset: 46
    });
    const niriRenderedLowerController = createController({
        niriPetPhysicalCrop: true,
        niriPetPhysicalCropBounds: { x: 0, y: 46, width: 1920, height: 1034 },
        niriPetPhysicalCropVirtualBounds: { x: 0, y: 0, width: 1920, height: 1080 },
        desktopWorkAreaTopInset: 14,
        niriWindowTopInset: 84,
        niriPetPhysicalCropVisibleTopInset: 84
    });
    const niriHeightReservedController = createController({}, {
        screen: { availTop: 0, height: 1066, availHeight: 1027 },
        screenY: 1
    });
    const niriRuntimeFallbackController = createController({
        niriWaylandRuntime: true
    }, {
        screen: { availTop: 0, height: 1066, availHeight: 1066 },
        screenY: 72
    });
    const plainController = createController(null);

    assert.equal(cropController.getNiriPetPhysicalCropTopInset(), 46);
    assert.equal(cropUnderWorkAreaController.getNiriPetPhysicalCropTopInset(), 60);
    assert.equal(workAreaController.getNiriPetPhysicalCropTopInset(), 46);
    assert.equal(cropController.getNiriPetVisibleTopSafeInset(), 46);
    assert.equal(cropUnderWorkAreaController.getNiriPetVisibleTopSafeInset(), 46);
    assert.equal(workAreaController.getNiriPetVisibleTopSafeInset(), 46);
    assert.equal(niriRenderedLowerController.getNiriPetPhysicalCropTopInset(), 60);
    assert.equal(niriRenderedLowerController.getNiriPetVisibleTopSafeInset(), 84);
    assert.equal(niriHeightReservedController.getNiriPetVisibleTopSafeInset(), 39);
    assert.equal(niriRuntimeFallbackController.getNiriPetPhysicalCropTopInset(), 0);
    assert.equal(niriRuntimeFallbackController.getNiriPetVisibleTopSafeInset(), 40);
    assert.equal(plainController.getNiriPetPhysicalCropTopInset(), 0);
    assert.equal(plainController.getNiriPetVisibleTopSafeInset(), 0);
});

test('tutorial css preserves niri crop compensation for DOM overlays and skip button', () => {
    const yuiGuideCss = fs.readFileSync(path.join(repoRoot, 'static', 'css', 'yui-guide.css'), 'utf8');
    const tutorialStylesCss = fs.readFileSync(path.join(repoRoot, 'static', 'css', 'tutorial-styles.css'), 'utf8');
    const indexCss = fs.readFileSync(path.join(repoRoot, 'static', 'css', 'index.css'), 'utf8');
    const noticesCss = fs.readFileSync(path.join(repoRoot, 'static', 'css', 'neko-notices.css'), 'utf8');
    const getRuleBody = (source, selector) => {
        const selectorIndex = source.indexOf(selector);
        assert.notEqual(selectorIndex, -1, `missing CSS rule for ${selector}`);
        const blockStart = source.indexOf('{', selectorIndex);
        const blockEnd = source.indexOf('}', blockStart);
        assert.notEqual(blockStart, -1, `missing CSS rule body start for ${selector}`);
        assert.notEqual(blockEnd, -1, `missing CSS rule body end for ${selector}`);
        return source.slice(blockStart + 1, blockEnd);
    };
    const yuiSkipRule = getRuleBody(yuiGuideCss, '#neko-tutorial-skip-btn');
    const pageSkipRule = getRuleBody(tutorialStylesCss, '.neko-page-tutorial-skip-btn');
    const statusToastRule = getRuleBody(noticesCss, '#status-toast {');

    assert.match(yuiGuideCss, /html\.neko-niri-pet-physical-crop \.yui-guide-overlay \{/);
    assert.match(yuiGuideCss, /calc\(var\(--neko-niri-pet-crop-offset-x, 0\) \* 1px\)/);
    assert.match(yuiGuideCss, /calc\(var\(--neko-niri-pet-crop-offset-y, 0\) \* 1px\)/);
    assert.match(yuiGuideCss, /transform-origin: 0 0;/);
    assert.match(
        yuiSkipRule,
        /--neko-tutorial-crop-safe-area-top: max\(var\(--neko-tutorial-safe-area-top, 0px\), calc\(var\(--neko-niri-pet-crop-offset-y, 0\) \* 1px\)\);/
    );
    assert.match(
        yuiSkipRule,
        /top: calc\(max\(14px, env\(safe-area-inset-top\)\) \+ var\(--neko-tutorial-crop-safe-area-top\)\);/
    );
    // skip-controller.js writes this button's look itself. A second copy here outranked it in the dark theme.
    assert.equal(tutorialStylesCss.includes('#neko-tutorial-skip-btn'), false);
    assert.match(
        pageSkipRule,
        /--neko-tutorial-crop-safe-area-top: max\(var\(--neko-tutorial-safe-area-top, 0px\), calc\(var\(--neko-niri-pet-crop-offset-y, 0\) \* 1px\)\);/
    );
    assert.match(
        pageSkipRule,
        /top: calc\(max\(18px, env\(safe-area-inset-top\)\) \+ var\(--neko-tutorial-crop-safe-area-top\)\);/
    );
    assert.match(
        statusToastRule,
        /--neko-status-toast-crop-safe-area-top: calc\(var\(--neko-niri-pet-crop-offset-y, 0\) \* 1px\);/
    );
    assert.match(
        statusToastRule,
        /top: calc\(20px \+ var\(--neko-status-toast-crop-safe-area-top\)\);/
    );
    assert.doesNotMatch(yuiSkipRule, /top: max\(14px, env\(safe-area-inset-top\)\);/);
    assert.doesNotMatch(pageSkipRule, /top: 18px;/);
    assert.doesNotMatch(statusToastRule, /top: 20px;/);
    assert.match(noticesCss, /top: calc\(10px \+ var\(--neko-status-toast-crop-safe-area-top\)\);/);
});

test('day6 chat cursor handoff clears external ownership without hiding the PC cursor', () => {
    const day6Source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/days/day6-agent-guide.js'), 'utf8');
    const sceneOrchestratorSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/scene-orchestrator.js'), 'utf8');
    const takeoverSource = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/core/interaction-takeover.js'), 'utf8');
    const directorSource = readDirectorSource(path.join(repoRoot, 'static'));
    const appInterpageSource = readJsParts(path.join(repoRoot, 'static', 'app/app-interpage'));

    const day6StatusSceneBlock = day6Source.split("id: 'day6_agent_status_master'")[1].split(
        "id: 'day6_plugin_side_panel'",
        1
    )[0];
    const takeoverCursorBlock = takeoverSource.split('        setExternalizedChatCursor(kind, options) {')[1].split(
        '        setExternalizedChatAvatarToolMenuOpen',
        1
    )[0];
    const directorClearBlock = directorSource.split('        clearExternalizedChatGuideTarget(options) {')[1].split(
        '        createAvatarFloatingUnionTarget',
        1
    )[0];
    const chatCursorMessageBlock = appInterpageSource.split("case 'yui_guide_set_chat_cursor': {")[1].split(
        'applyYuiGuideChatCursor(cursorKind, cursorOptions);',
        1
    )[0];
    const chatCursorClearBlock = appInterpageSource.split('        if (!kind) {')[1].split(
        '            hideYuiGuideChatCursorElement();',
        1
    )[0];
    const earlyCursorHandoffIndex = sceneOrchestratorSource.indexOf('director.clearExternalizedChatGuideTarget({\n                    clearCursor: true');
    const sceneExtraCleanupIndex = sceneOrchestratorSource.indexOf('director.clearSceneExtraSpotlights();');

    assert.match(day6StatusSceneBlock, /clearExternalizedChatCursorOnEnter:\s*true/);
    assert.ok(earlyCursorHandoffIndex >= 0);
    assert.ok(sceneExtraCleanupIndex > earlyCursorHandoffIndex);
    assert.match(sceneOrchestratorSource, /shouldClearExternalizedChatCursor[\s\S]*director\.clearExternalizedChatGuideTarget\(\{\s*clearCursor:\s*true,\s*preservePcOverlayCursor:\s*true\s*\}\);/);
    assert.match(sceneOrchestratorSource, /!shouldClearExternalizedChatCursor[\s\S]*director\.clearExternalizedChatGuideTarget\(\{[\s\S]*clearCursor:\s*shouldClearExternalizedChatCursor[\s\S]*preservePcOverlayCursor:\s*shouldClearExternalizedChatCursor/);
    assert.match(takeoverCursorBlock, /preservePcOverlayCursor:\s*!!\(options && options\.preservePcOverlayCursor === true\)/);
    assert.match(directorClearBlock, /const shouldPreservePcOverlayCursor = !!\(options && options\.preservePcOverlayCursor === true\)/);
    assert.match(directorClearBlock, /const currentCursorPoint = this\.overlay\.getCursorPosition\(\)/);
    assert.match(directorClearBlock, /this\.overlay\.syncCursorPosition\(currentCursorPoint\.x, currentCursorPoint\.y, true\)/);
    assert.match(chatCursorMessageBlock, /preservePcOverlayCursor:\s*message\.preservePcOverlayCursor === true/);
    assert.match(chatCursorClearBlock, /isYuiGuidePcCursorOnlyMode\(\) && normalizedOptions\.preservePcOverlayCursor !== true/);
});

test('day2 props tour never picks a prop up for the player, and points at three by name in the order of the line', async () => {
    // 道具就挂在聊天条外面，点一下是「拿起来」：引导只让聊天窗把它们摆出来，光标指过去，不替用户点。
    // 完整聊天窗还是老样子：点开弹层、讲完再点一下收起
    const { OperationRegistry } = require('./tutorial/core/operation-registry.js');
    for (const hanging of [true, false]) {
        const calls = [];
        const button = {
            classList: { contains: name => hanging && name === 'compact-input-tool-item-avatar' },
            click() { calls.push('click'); },
        };
        const director = {
            isHomeChatExternalized: () => false,
            resolveAvatarFloatingSelector: key => (key === 'chat-avatar-tools' ? button : null),
            getVisibleChatAvatarToolMenuPopover: () => !hanging,
            setChatAvatarToolMenuOpen: open => calls.push(open ? 'open' : 'close'),
            waitForAvatarToolMenuTargets: async () => [1, 2, 3],
            keepAvatarToolButtonHighlightedAfterMenuOpen: () => calls.push('highlight'),
            getAvatarFloatingNarrationDurationMs: () => 8000,
            tourAvatarToolMenuItems: async (dwellMs) => {
                assert.ok(dwellMs >= 180 && dwellMs <= 2600, `dwell ${dwellMs}`);
                calls.push('tour');
            },
            clearSceneExtraSpotlights: () => calls.push('clear'),
            waitForSceneDelay: async () => {},
        };
        const registry = new OperationRegistry(director);
        const narration = Promise.resolve().then(() => { calls.push('narration-done'); });
        const ok = await registry.runShowAvatarToolsThenHideAfterNarration({}, null, Date.now(), narration);
        assert.strictEqual(ok, true);
        const actions = calls.filter(name => name !== 'narration-done');
        assert.deepStrictEqual(actions, hanging
            ? ['open', 'highlight', 'tour', 'close', 'clear']
            : ['click', 'highlight', 'click', 'close']);
    }
});

test('day2 props tour does not start once the guide has been stopped', async () => {
    const { OperationRegistry } = require('./tutorial/core/operation-registry.js');
    for (const finished of [true, false]) {
        const calls = [];
        const registry = new OperationRegistry({
            isHomeChatExternalized: () => true,
            setChatAvatarToolMenuOpen: open => calls.push(open ? 'open' : 'close'),
            getAvatarFloatingNarrationDurationMs: () => 8000,
            tourAvatarToolMenuItems: async () => { calls.push('tour'); },
            waitForSceneDelay: async () => finished,
        });
        await registry.runShowAvatarToolsThenHideAfterNarration({}, null, Date.now(), Promise.resolve());
        assert.strictEqual(calls.includes('tour'), finished);
    }
    // 巡览自己也先看一眼：点亮、藏首页光标都在这之后
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/director/avatar-rounds.js'), 'utf8');
    const block = source.split('        async tourExternalizedChatTargets(kind, count, options) {')[1].split('\n        },', 1)[0];
    assert.ok(block.indexOf('if (this.isStopping())') < block.indexOf('this.clearHomeSpotlightsForExternalizedChat()'));
});

test('the hanging props are looked up by name, not by their place on the bar', () => {
    // 那一串里道具和工具混在一起、先后由用户定，按位置取前三个会指到别的东西上
    const source = fs.readFileSync(path.join(repoRoot, 'static', 'tutorial/yui-guide/director/avatar-rounds.js'), 'utf8');
    const block = source.split('        getHangingChatPropTargets() {')[1].split('\n        },', 1)[0];
    assert.match(block, /\['fist', 'lollipop', 'hammer'\]/);
    const targetsBlock = source.split('        getChatAvatarToolMenuTargets(limit) {')[1].split('\n        },', 1)[0];
    assert.ok(
        targetsBlock.indexOf('this.getHangingChatPropTargets()') < targetsBlock.indexOf('this.getVisibleChatAvatarToolMenuPopover()'),
        'the hanging props come before the popover of the full chat'
    );
});
