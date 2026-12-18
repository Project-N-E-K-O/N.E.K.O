const { readMigratedPartSource } = require('./app-part-test-utils.cjs');
const { flatDomainScript } = require('../tests/helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = flatDomainScript('static/app/app-proactive.js');

test('tutorial suppression rejects late vision acquisition at every async boundary', async () => {
    for (const stage of ['prepare', 'backend', 'stream', 'manual-stream']) {
        const acquiresStream = stage === 'stream' || stage === 'manual-stream';
        const listeners = new Map();
        let settle;
        let enterStage;
        const entered = new Promise((resolve) => { enterStage = resolve; });
        const gate = new Promise((resolve) => { settle = resolve; });
        let stopped = 0;
        let promptCalls = 0;
        const stream = { getTracks() { return [{ stop() { stopped += 1; } }]; } };
        const state = { isRecording: true, proactiveVisionEnabled: true, proactiveChatEnabled: true, proactiveVisionChatEnabled: true };
        const window = {
            appState: state, appConst: {},
            addEventListener(type, listener) { listeners.set(type, listener); },
            prepareRememberedWindowCapture: async () => {
                if (stage === 'prepare') { enterStage(); await gate; }
                return { required: false, allowed: true };
            },
            appScreen: {
                fetchBackendScreenshot: async () => {
                    if (stage === 'backend') { enterStage(); await gate; }
                    return { dataUrl: null };
                },
                acquireOrReuseCachedStream: async () => {
                    promptCalls += 1;
                    enterStage();
                    await gate;
                    state.screenCaptureStream = stream;
                    return stream;
                }
            }
        };
        vm.runInNewContext(source, {
            window,
            document: {
                addEventListener() {},
                getElementById() {
                    return stage === 'manual-stream' ? { classList: { contains() { return true; } } } : null;
                }
            },
            localStorage: { getItem() { return null; } },
            console, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {}
        });
        const pending = window.acquireProactiveVisionStream();
        await entered;
        listeners.get('neko:home-tutorial-features-suppressed')({ detail: { active: true, source: 'director' } });
        window.releaseProactiveVisionStream(); // Begin-time release has no late stream yet.
        settle();
        assert.equal(await pending, false, stage);
        assert.equal(promptCalls, acquiresStream ? 1 : 0, 'no prompt after earlier suppression');
        assert.equal(stopped, stage === 'stream' ? 1 : 0, 'release the late cached track');
        assert.equal(state.screenCaptureStream == null, stage !== 'manual-stream', 'manual sharing remains protected');
        await window.acquireProactiveVisionStream();
        assert.equal(promptCalls, acquiresStream ? 1 : 0, 'already suppressed calls never acquire');
    }
});

test('both proactive screenshot acquisitions release late streams under suppression', async () => {
    for (const targetAcquire of [1, 2]) {
        const listeners = new Map();
        let settle;
        let entered;
        const waiting = new Promise((resolve) => { entered = resolve; });
        const gate = new Promise((resolve) => { settle = resolve; });
        let acquisitions = 0;
        let frames = 0;
        let stopped = 0;
        let backendCalls = 0;
        const state = { isRecording: true, proactiveVisionEnabled: true };
        const window = {
            appState: state, appConst: {},
            addEventListener(type, listener) { listeners.set(type, listener); },
            appScreen: {
                acquireOrReuseCachedStream: async () => {
                    acquisitions += 1;
                    if (acquisitions === targetAcquire) { entered(); await gate; }
                    const stream = { getTracks() { return [{ stop() { stopped += 1; } }]; } };
                    state.screenCaptureStream = stream;
                    return stream;
                },
                captureFrameFromStream: async () => { frames += 1; return null; },
                fetchBackendScreenshot: async () => { backendCalls += 1; return { dataUrl: null }; }
            }
        };
        vm.runInNewContext(source, {
            window,
            document: { addEventListener() {}, getElementById() { return null; } },
            localStorage: { getItem() { return null; } },
            console, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {}
        });
        const pending = window.appProactive.captureProactiveChatScreenshotWithSource();
        await waiting;
        listeners.get('neko:home-tutorial-features-suppressed')({ detail: { active: true, source: 'director' } });
        settle();
        assert.equal((await pending).dataUrl, null);
        assert.equal(frames, targetAcquire - 1, 'do not extract a frame from the late stream');
        assert.equal(backendCalls, 0, 'do not fall back to another capture after suppression');
        assert.equal(stopped, targetAcquire, 'discard any first black stream and release the late one');
        assert.equal(state.screenCaptureStream, null);
    }
});

test('every successful proactive screenshot route rechecks tutorial and privacy suppression', async () => {
    for (const blocker of ['tutorial', 'privacy']) {
        for (const route of ['cached', 'native', 'stream', 'retry', 'backend']) {
            const listeners = new Map();
            let settle;
            let enter;
            const entered = new Promise((resolve) => { enter = resolve; });
            const gate = new Promise((resolve) => { settle = resolve; });
            let frames = 0;
            let stopped = 0;
            const stream = {
                active: true,
                getTracks() { return [{ stop() { stopped += 1; } }]; },
                getVideoTracks() { return [{ readyState: 'live' }]; }
            };
            const delayedFrame = async () => { enter(); await gate; return { dataUrl: 'FRAME' }; };
            const state = {
                isRecording: true, proactiveVisionEnabled: true,
                screenCaptureStream: route === 'cached' ? stream : null,
                selectedScreenSourceId: route === 'native' ? 'screen:0' : null
            };
            const window = {
                appState: state, appConst: {},
                addEventListener(type, listener) { listeners.set(type, listener); },
                getDesktopCaptureProvider: () => route === 'native' ? { captureSourceAsDataUrl() {} } : null,
                captureDesktopSourceWithTimeout: async () => {
                    await delayedFrame(); return { success: true, dataUrl: 'NATIVE' };
                },
                appScreen: {
                    acquireOrReuseCachedStream: async () => {
                        if (route === 'backend') return null;
                        state.screenCaptureStream = stream;
                        return stream;
                    },
                    captureFrameFromStream: async () => {
                        frames += 1;
                        if (route === 'retry' && frames === 1) return null;
                        return delayedFrame();
                    },
                    fetchBackendScreenshot: delayedFrame,
                    scheduleScreenCaptureIdleCheck() {}
                }
            };
            vm.runInNewContext(source, {
                window,
                document: { addEventListener() {}, getElementById() { return null; } },
                localStorage: { getItem() { return null; } },
                console, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {}
            });
            const pending = window.appProactive.captureProactiveChatScreenshotWithSource();
            await entered;
            if (blocker === 'privacy') state.proactiveVisionEnabled = false;
            else listeners.get('neko:home-tutorial-features-suppressed')({ detail: { active: true, source: 'director' } });
            settle();
            assert.equal((await pending).dataUrl, null, route);
            assert.equal(frames, route === 'native' || route === 'backend' ? 0 : (route === 'retry' ? 2 : 1));
            assert.equal(state.screenCaptureStream == null, true, route);
            assert.equal(stopped, route === 'native' || route === 'backend' ? 0 : (route === 'retry' ? 2 : 1));
        }
    }
});

test('request_screenshot rechecks tutorial suppression immediately before sending', async () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const branch = websocketSource.indexOf("response.type === 'request_screenshot'");
    const start = websocketSource.indexOf('(async function () {', branch);
    const end = websocketSource.indexOf('})();', start) + 5;
    for (const paired of [true, false]) {
        for (const phase of ['before', 'during', 'none']) {
            let suppressed = phase === 'before';
            let captures = 0;
            const sent = [];
            const window = {
                isNekoHomeTutorialProactiveSuppressed: () => suppressed,
                captureProactiveChatScreenshot: async () => { captures += 1; suppressed = phase === 'during'; return 'FRAME'; }
            };
            if (paired) window.appProactive = {
                captureProactiveChatScreenshotWithSource: async () => {
                    captures += 1;
                    suppressed = phase === 'during';
                    return { dataUrl: 'FRAME', captureType: 'screen' };
                }
            };
            await vm.runInNewContext(websocketSource.slice(start, end), {
                window, S: { socket: { readyState: 1, send(value) { sent.push(value); } } },
                response: { request_id: 'current-round' }, WebSocket: { OPEN: 1 }, console
            });
            assert.equal(sent.length, 1, 'always resolve the backend screenshot request');
            assert.equal(JSON.parse(sent[0]).data, phase === 'none' ? 'FRAME' : '');
            assert.equal(JSON.parse(sent[0]).declined === true, phase !== 'none');
            assert.equal(JSON.parse(sent[0]).request_id, 'current-round');
            assert.equal(captures, phase === 'before' ? 0 : 1);
        }
    }
});

test('screenshot replies correlate all paths and preserve legacy-server and ordinary failure contracts', async () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const branch = websocketSource.indexOf("response.type === 'request_screenshot'");
    const start = websocketSource.indexOf('(async function () {', branch);
    const end = websocketSource.indexOf('})();', start) + 5;
    for (const requestId of [undefined, 'current-round']) {
        for (const route of ['success', 'declined', 'error-privacy', 'error-tutorial', 'error-normal', 'empty', 'legacy-success', 'closed']) {
            const sent = [];
            let tutorial = false;
            const state = {
                proactiveVisionEnabled: true,
                socket: { readyState: route === 'closed' ? 3 : 1, send(raw) { sent.push(JSON.parse(raw)); } }
            };
            const window = {
                isNekoHomeTutorialProactiveSuppressed: () => tutorial,
                captureProactiveChatScreenshot: async () => 'LEGACY',
                appProactive: {
                    captureProactiveChatScreenshotWithSource: async () => {
                        if (route === 'declined') return { dataUrl: 'IGNORE', declined: true };
                        if (route.startsWith('error-')) {
                            if (route === 'error-privacy') state.proactiveVisionEnabled = false;
                            if (route === 'error-tutorial') tutorial = true;
                            throw new Error('synthetic capture failure');
                        }
                        return { dataUrl: route === 'empty' ? null : 'FRAME', captureType: 'screen' };
                    }
                }
            };
            if (route === 'legacy-success') delete window.appProactive;
            await vm.runInNewContext(websocketSource.slice(start, end), {
                window, S: state, response: { request_id: requestId },
                WebSocket: { OPEN: 1 }, console: { warn() {} }
            });
            const replies = !['error-normal', 'empty', 'closed'].includes(route);
            assert.equal(sent.length, replies ? 1 : 0, route);
            if (!replies) continue;
            assert.equal(sent[0].request_id, requestId, route);
            assert.equal(Object.hasOwn(sent[0], 'request_id'), requestId !== undefined, route);
            const declined = ['declined', 'error-privacy', 'error-tutorial'].includes(route);
            assert.equal(sent[0].declined === true, declined, route);
            assert.equal(sent[0].data, declined ? '' : (route === 'legacy-success' ? 'LEGACY' : 'FRAME'), route);
        }
    }
});

test('click-guide activation stops vision and releases only automatic capture', () => {
    for (const manualSharing of [false, true]) {
        const listeners = new Map();
        let stopped = 0;
        let cleared = 0;
        const stream = { getTracks() { return [{ stop() { stopped += 1; } }]; } };
        const state = {
            isRecording: true, proactiveVisionEnabled: true,
            screenCaptureStream: stream, proactiveVisionFrameTimer: 1
        };
        const window = {
            appState: state, appConst: {},
            addEventListener(type, listener) { listeners.set(type, listener); }
        };
        vm.runInNewContext(source, {
            window,
            document: {
                addEventListener() {},
                getElementById() { return { classList: { contains() { return manualSharing; } } }; }
            },
            localStorage: { getItem() { return null; } },
            console, clearTimeout() {}, setInterval() { return 1; }, clearInterval() { cleared += 1; }
        });
        window.isNekoClickGuideActive = true;
        listeners.get('neko:click-guide-active')({ detail: { active: true } });
        assert.equal(state.proactiveVisionFrameTimer, null);
        assert.equal(cleared, 1);
        assert.equal(stopped, manualSharing ? 0 : 1);
        assert.equal(state.screenCaptureStream == null, !manualSharing);
    }
});

test('click-guide release restores chat after its timer expires while suppressed', async () => {
    const listeners = new Map();
    const timers = new Map();
    let nextTimer = 0;
    const state = {
        isRecording: true,
        proactiveChatEnabled: true,
        proactiveNewsChatEnabled: true,
        proactiveVisionEnabled: false,
        proactiveChatInterval: 15
    };
    const window = {
        appState: state, appConst: {},
        addEventListener(type, listener) { listeners.set(type, listener); }
    };
    vm.runInNewContext(source, {
        window,
        document: { addEventListener() {}, getElementById() { return null; } },
        localStorage: { getItem() { return null; } },
        console,
        setTimeout(fn) { timers.set(++nextTimer, fn); return nextTimer; },
        clearTimeout(id) { timers.delete(id); },
        setInterval() { return 1; },
        clearInterval() {}
    });
    const release = () => listeners.get('neko:click-guide-active')({ detail: { active: false } });
    release();
    assert.equal(timers.size, 0, 'release must not initialize the scheduler early');
    state._proactiveSchedulerInitialized = true;
    window.scheduleProactiveChat();
    assert.equal(timers.size, 1);
    window.isNekoClickGuideActive = true;
    const timer = timers.get(state.proactiveChatTimer);
    timers.delete(state.proactiveChatTimer);
    await timer();
    assert.equal(state.proactiveChatTimer, null);
    assert.equal(timers.size, 0, 'the guide blocks rearming the expired timer');
    window.isNekoClickGuideActive = false;
    release();
    assert.equal(timers.size, 1, 'release must restore the chat timer');

    listeners.get('neko:home-tutorial-features-suppressed')({ detail: { active: true, source: 'director' } });
    release();
    assert.equal(timers.size, 0, 'other tutorial sources must still block rearming');
});

test('overlapping tutorial sources keep vision stopped until the final release', () => {
    const listeners = new Map();
    let intervalCount = 0;
    const window = {
        // The voice-call heartbeat needs Proactive Chat and its Screen Share option on.
        appState: { isRecording: true, proactiveVisionEnabled: true, proactiveChatEnabled: true, proactiveVisionChatEnabled: true },
        appConst: {},
        addEventListener(type, listener) { listeners.set(type, listener); }
    };
    vm.runInNewContext(source, {
        window,
        document: { addEventListener() {}, getElementById() { return null; } },
        localStorage: { getItem() { return null; } },
        console,
        setInterval(callback, delay) {
            // The system-sleep clock sampler runs independently of vision.
            if (callback.name === '_checkWallClockJump') {
                assert.equal(delay, 15000);
                return -1;
            }
            intervalCount += 1;
            return intervalCount;
        },
        clearInterval() {},
        setTimeout() { return 0; },
        clearTimeout() {}
    });
    const emit = (active, source) => listeners.get('neko:home-tutorial-features-suppressed')({
        detail: { active, source }
    });
    emit(true, 'yui-guide-director');
    emit(true, 'avatar-reload-override');
    emit(true, 'yui-guide-director'); // Enforce repeats must not create extra holds.
    emit(false, 'avatar-reload-override');
    assert.equal(window.appProactive.isHomeTutorialFeatureSuppressed(), true);
    assert.equal(intervalCount, 0);
    emit(false, 'yui-guide-director');
    assert.equal(window.appProactive.isHomeTutorialFeatureSuppressed(), false);
    assert.equal(intervalCount, 1);

    emit(true); // Feature controller's begin/end have no source field.
    emit(true, 'avatar-reload-override');
    emit(false);
    assert.equal(window.appProactive.isHomeTutorialFeatureSuppressed(), true);
    assert.equal(intervalCount, 1);
    emit(false, 'avatar-reload-override');
    assert.equal(window.appProactive.isHomeTutorialFeatureSuppressed(), false);
    assert.equal(intervalCount, 2);
});

test('proactive scheduler re-arms after new-user icebreaker suppression', () => {
    assert.match(source, /function getNewUserIcebreakerRetryDelayMs\(\)/);
    assert.match(source, /function getNewUserIcebreakerBlockingRetryMs\(\)/);

    const blockingStart = source.indexOf('function getNewUserIcebreakerBlockingRetryMs()');
    assert.notEqual(blockingStart, -1, 'missing blocking retry helper');
    const blockingEnd = source.indexOf('const store = readNewUserIcebreakerStore();', blockingStart);
    assert.notEqual(blockingEnd, -1, 'missing blocking retry persisted-store branch');
    const activeSessionBlock = source.slice(blockingStart, blockingEnd);
    assert.match(activeSessionBlock, /return getNewUserIcebreakerRetryDelayMs\(\);/);
    assert.doesNotMatch(activeSessionBlock, /return NEW_USER_ICEBREAKER_BLOCKING_WINDOW_MS;/);

    const scheduleStart = source.indexOf('function scheduleProactiveChat()');
    assert.notEqual(scheduleStart, -1, 'missing proactive scheduler function');

    const preconditionStart = source.indexOf('if (!canTriggerProactively()) {', scheduleStart);
    assert.notEqual(preconditionStart, -1, 'missing proactive precondition guard block');
    const preconditionEnd = source.indexOf('return;', preconditionStart);
    assert.notEqual(preconditionEnd, -1, 'missing proactive return in precondition block');
    const preconditionBlock = source.slice(preconditionStart, preconditionEnd);

    assert.match(preconditionBlock, /var icebreakerRetryMs = getNewUserIcebreakerBlockingRetryMs\(\);/);
    assert.match(preconditionBlock, /S\.proactiveChatTimer = setTimeout\(scheduleProactiveChat, icebreakerRetryMs \+ 250\);/);

    const activeStart = source.indexOf('if (isNewUserIcebreakerPeriodActive()) {', scheduleStart);
    assert.notEqual(activeStart, -1, 'missing active icebreaker suppression block');
    const activeEnd = source.indexOf('return;', activeStart);
    assert.notEqual(activeEnd, -1, 'missing active icebreaker return');
    const activeBlock = source.slice(activeStart, activeEnd);
    assert.match(activeBlock, /getNewUserIcebreakerBlockingRetryMs\(\) \|\| getNewUserIcebreakerRetryDelayMs\(\)/);
});

test('youtube login does not enable the unrelated personal dynamics mode', () => {
    const source = readMigratedPartSource('static/app/app-proactive.js', { transpile: false });
    assert.match(
        source,
        /new Set\(\['bilibili', 'douyin', 'kuaishou', 'weibo', 'reddit', 'twitter'\]\)/
    );
    const personalPlatformStart = source.indexOf('async function getAvailablePersonalPlatforms()');
    const personalPlatformEnd = source.indexOf('mod.getAvailablePersonalPlatforms', personalPlatformStart);
    const personalPlatformBlock = source.slice(personalPlatformStart, personalPlatformEnd);
    assert.match(personalPlatformBlock, /personalFeedPlatforms\.has\(platform\) && info\.has_cookies/);
    assert.doesNotMatch(personalPlatformBlock, /personalFeedPlatforms[^;]*youtube/);
});


test('request_screenshot declines privacy before capture and after an async capture', async () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const branch = websocketSource.indexOf("response.type === 'request_screenshot'");
    const start = websocketSource.indexOf('(async function () {', branch);
    const end = websocketSource.indexOf('})();', start) + 5;
    for (const phase of ['before', 'during', 'none']) {
        let enabled = phase !== 'before';
        let captures = 0;
        const sent = [];
        const window = {
            appProactive: {
                isProactiveVisionEnabledNow: () => enabled,
                captureProactiveChatScreenshotWithSource: async () => {
                    captures += 1;
                    if (phase === 'during') enabled = false;
                    return { dataUrl: 'FRAME', captureType: 'screen' };
                }
            }
        };
        await vm.runInNewContext(websocketSource.slice(start, end), {
            window, S: { socket: { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } } },
            response: {}, WebSocket: { OPEN: 1 }, console
        });
        assert.equal(sent.length, 1);
        assert.equal(sent[0].declined === true, phase !== 'none');
        assert.equal(sent[0].data, phase === 'none' ? 'FRAME' : '');
        assert.equal(captures, phase === 'before' ? 0 : 1);
    }
});

test('request_screenshot privacy check: shared consent rule, and its fallback when the module lacks it', async () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const branch = websocketSource.indexOf("response.type === 'request_screenshot'");
    const start = websocketSource.indexOf('(async function () {', branch);
    const end = websocketSource.indexOf('})();', start) + 5;
    const cases = [
        // [module exposes isVisionConsentHeldNow, its answer, window value, latest saved value, declined]
        [true, true, false, false, false],
        [true, false, true, true, true],
        // Fallback: a revocation on either side declines.
        [false, null, true, true, false],
        [false, null, false, true, true],
        [false, null, true, false, true],
        [false, null, false, false, true],
    ];
    for (const [hasHeld, held, own, saved, declined] of cases) {
        const sent = [];
        const appProactive = {
            isProactiveVisionEnabledNow: () => saved,
            captureProactiveChatScreenshotWithSource: async () => ({ dataUrl: 'FRAME', captureType: 'screen' })
        };
        if (hasHeld) appProactive.isVisionConsentHeldNow = () => held;
        await vm.runInNewContext(websocketSource.slice(start, end), {
            window: { appProactive },
            S: { proactiveVisionEnabled: own, socket: { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } } },
            response: {}, WebSocket: { OPEN: 1 }, console
        });
        const label = JSON.stringify({ hasHeld, held, own, saved });
        assert.equal(sent.length, 1, label);
        assert.equal(sent[0].declined === true, declined, label);
        assert.equal(sent[0].data, declined ? '' : 'FRAME', label);
    }
});

test('request_screenshot forwards a remembered-window decline instead of waiting for timeout', async () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const branch = websocketSource.indexOf("response.type === 'request_screenshot'");
    const start = websocketSource.indexOf('(async function () {', branch);
    const end = websocketSource.indexOf('})();', start) + 5;
    const sent = [];
    await vm.runInNewContext(websocketSource.slice(start, end), {
        window: { appProactive: { captureProactiveChatScreenshotWithSource: async () => ({ dataUrl: null, declined: true }) } },
        S: { socket: { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } } },
        response: {}, WebSocket: { OPEN: 1 }, console
    });
    assert.deepEqual(sent, [{ action: 'screenshot_response', data: '', declined: true }]);
});


test('screenshot exceptions and legacy replies keep privacy separate from technical failure', async () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const branch = websocketSource.indexOf("response.type === 'request_screenshot'");
    const start = websocketSource.indexOf('(async function () {', branch);
    const end = websocketSource.indexOf('})();', start) + 5;
    for (const paired of [true, false]) {
        for (const blocked of [true, false]) {
            for (const throws of [true, false]) {
                let enabled = true;
                const state = { proactiveVisionEnabled: true };
                const sent = [];
                async function capture() {
                    enabled = !blocked;
                    state.proactiveVisionEnabled = enabled;
                    if (throws) throw new Error('synthetic capture exception');
                    return 'FRAME';
                }
                const window = { captureProactiveChatScreenshot: capture };
                if (paired) window.appProactive = {
                    isProactiveVisionEnabledNow: () => enabled,
                    captureProactiveChatScreenshotWithSource: async () => ({ dataUrl: await capture() })
                };
                state.socket = { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } };
                await vm.runInNewContext(websocketSource.slice(start, end), {
                    window, S: state, response: {}, WebSocket: { OPEN: 1 }, console: { warn() {} }
                });
                if (blocked) {
                    assert.deepEqual(sent, [{ action: 'screenshot_response', data: '', declined: true }]);
                } else if (throws) {
                    assert.equal(sent.length, 0, 'technical exceptions still allow the backend timeout fallback');
                } else {
                    assert.equal(sent.length, 1);
                    assert.equal(sent[0].data, 'FRAME');
                    assert.equal(sent[0].declined, undefined);
                }
            }
        }
    }
});


test('live vision consent sends a typed snapshot only on an open socket', () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const start = websocketSource.indexOf('    function syncProactiveVisionConsent(');
    const end = websocketSource.indexOf('    function ensureWebSocketOpen(', start);
    const sent = [];
    const state = { proactiveVisionEnabled: true, socket: { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } } };
    const mod = {};
    const window = {};
    vm.runInNewContext(websocketSource.slice(start, end), { window, S: state, mod, WebSocket: { OPEN: 1 }, console: { warn() {} } });
    mod.syncProactiveVisionConsent(false);
    mod.syncProactiveVisionConsent(true);
    state.proactiveVisionEnabled = false;
    mod.syncProactiveVisionConsent();
    assert.deepEqual(sent, [false, true, false].map(enabled => ({ action: 'proactive_vision_consent', enabled })));
    state.socket.readyState = 0;
    mod.syncProactiveVisionConsent(false);
    assert.equal(sent.length, 3);
    state.socket = null;
    mod.syncProactiveVisionConsent(false);
    state.socket = { readyState: 1, send() { throw new Error('synthetic disconnect'); } };
    assert.doesNotThrow(() => mod.syncProactiveVisionConsent(false));
    state.socket = { readyState: 1, send() { assert.fail('unknown consent must not be sent'); } };
    state.proactiveVisionEnabled = undefined;
    mod.syncProactiveVisionConsent();
});


test('a screenshot taken before a revocation never rides a later request', () => {
    // The text-chat gate needs the two switches too (holdsProactiveVisionStream).
    const window = {
        appState: { proactiveVisionEnabled: true, proactiveChatEnabled: true, proactiveVisionChatEnabled: true },
        appConst: {},
        addEventListener() {},
    };
    let sharedSettings = null;
    vm.runInNewContext(source, {
        window,
        document: { addEventListener() {}, getElementById() { return null; } },
        localStorage: { getItem(key) { return key === 'project_neko_settings' ? sharedSettings : null; } },
        console, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {}
    });
    const proactive = window.appProactive;
    const makeBody = () => ({
        enabled_modes: ['vision', 'window', 'news'],
        screenshot_data: 'data:image/jpeg;base64,AAAA',
        screenshot_allow_desktop_fallback: true,
        avatar_position: { centerX: 0.5 },
        window_title: 'Editor',
    });

    const seqAtCapture = proactive.currentProactiveVisionRevocationSeq();
    proactive.noteProactiveVisionConsent(true);
    const untouched = makeBody();
    assert.equal(proactive.discardVisionRevokedSince(untouched, seqAtCapture), false);
    assert.deepEqual(untouched, makeBody(), 'enabling alone keeps the image');

    // Revoke, then re-enable before the request goes out.
    proactive.noteProactiveVisionConsent(false);
    proactive.noteProactiveVisionConsent(true);
    const revoked = makeBody();
    assert.equal(proactive.discardVisionRevokedSince(revoked, seqAtCapture), true);
    assert.deepEqual(revoked, { enabled_modes: ['news'] }, 'window shares the vision consent gate');

    // Screenshot failed but the window title was attached: still vision consent.
    const titleOnly = { enabled_modes: ['window', 'news'], window_title: 'Editor' };
    assert.equal(proactive.discardVisionRevokedSince(titleOnly, seqAtCapture), true);
    assert.deepEqual(titleOnly, { enabled_modes: ['news'] });
    const noVision = { enabled_modes: ['news'] };
    assert.equal(proactive.discardVisionRevokedSince(noVision, seqAtCapture), false);

    // Proactive Chat or its Screen Share option off, revocation sequence unchanged
    // (e.g. turned off in another window, this one not synced yet): drop too.
    for (const key of ['proactiveChatEnabled', 'proactiveVisionChatEnabled']) {
        window.appState[key] = false;
        const switchedOff = makeBody();
        const seqNow = proactive.currentProactiveVisionRevocationSeq();
        assert.equal(proactive.discardVisionRevokedSince(switchedOff, seqNow), true, key);
        assert.deepEqual(switchedOff, { enabled_modes: ['news'] }, key);
        window.appState[key] = true;
    }

    const later = makeBody();
    assert.equal(
        proactive.discardVisionRevokedSince(later, proactive.currentProactiveVisionRevocationSeq()),
        false,
        'a capture started after the revocation is unaffected',
    );

    // Another window revoked: localStorage already says off, while this window's
    // state and revocation seq have not seen the sync event yet.
    sharedSettings = JSON.stringify({ proactiveVisionEnabled: false });
    assert.equal(window.appState.proactiveVisionEnabled, true);
    const crossWindow = makeBody();
    assert.equal(
        proactive.discardVisionRevokedSince(crossWindow, proactive.currentProactiveVisionRevocationSeq()),
        true,
    );
    assert.equal(crossWindow.screenshot_data, undefined);
});

test('theater-only proactive mode schedules and legacy mini-game flag alone does not', () => {
    const state = { proactiveChatEnabled: true, proactiveTheaterInviteEnabled: true };
    const window = { appState: state, appConst: {}, addEventListener() {} };
    vm.runInNewContext(source, {
        window, document: { addEventListener() {}, getElementById() { return null; } },
        localStorage: { getItem() { return null; } }, console, clearTimeout() {}, setInterval() {}, clearInterval() {}
    });
    assert.equal(window.appProactive.hasAnyChatModeEnabled(), true);
    assert.equal(window.appProactive.canTriggerProactively(), true);
    state.proactiveTheaterInviteEnabled = false;
    assert.equal(!!window.appProactive.hasAnyChatModeEnabled(), false);
    assert.equal(window.appProactive.canTriggerProactively(), false);
    // Legacy persisted proactiveMiniGameInviteEnabled alone must not enable proactive chat.
    state.proactiveMiniGameInviteEnabled = true;
    assert.equal(!!window.appProactive.hasAnyChatModeEnabled(), false);
    assert.equal(window.appProactive.canTriggerProactively(), false);
});

test('triggerProactiveChat omits mini_game_invite_enabled and skips legacy-only flag', async () => {
    const fetches = [];
    const state = {
        proactiveChatEnabled: true,
        proactiveTheaterInviteEnabled: false,
        proactiveMiniGameInviteEnabled: true,
        proactiveChatInterval: 15,
    };
    const window = {
        appState: state,
        appConst: {},
        lanlan_config: { lanlan_name: 'Yui' },
        addEventListener() {},
    };
    vm.runInNewContext(source, {
        window,
        document: { addEventListener() {}, getElementById() { return null; } },
        localStorage: { getItem() { return null; } },
        console,
        fetch: async (url, init) => {
            fetches.push({ url, body: JSON.parse(init.body) });
            return { status: 200, ok: true, json: async () => ({ success: true, action: 'pass' }) };
        },
        setTimeout,
        clearTimeout,
        setInterval() {},
        clearInterval() {},
    });
    // Legacy proactiveMiniGameInviteEnabled alone must not fire a network request.
    await window.appProactive.triggerProactiveChat();
    assert.equal(fetches.length, 0);

    // Enabling theater fires the request with theater_invite_enabled and without mini_game_invite_enabled.
    state.proactiveTheaterInviteEnabled = true;
    await window.appProactive.triggerProactiveChat();
    assert.equal(fetches.length, 1);
    assert.equal(fetches[0].url, '/api/proactive_chat');
    assert.equal(fetches[0].body.theater_invite_enabled, true);
    assert.equal('mini_game_invite_enabled' in fetches[0].body, false);
});

test('typing pushes a nearer proactive tick to 30s after the last input at any interval', async () => {
    const docListeners = new Map();
    const timers = new Map();
    let nextTimer = 0;
    let now = 1_000_000;
    class FakeDate extends Date { static now() { return now; } }
    const state = {
        isRecording: true,
        proactiveChatEnabled: true,
        proactiveNewsChatEnabled: true,
        proactiveVisionEnabled: false,
        proactiveChatInterval: 45,
        _proactiveSchedulerInitialized: true
    };
    const window = { appState: state, appConst: {}, addEventListener() {} };
    vm.runInNewContext(source, {
        window,
        Date: FakeDate,
        document: {
            addEventListener(type, listener) { docListeners.set(type, listener); },
            getElementById() { return null; }
        },
        localStorage: { getItem() { return null; } },
        console,
        setTimeout(fn, ms) { timers.set(++nextTimer, { fn, ms }); return nextTimer; },
        clearTimeout(id) { timers.delete(id); },
        setInterval() { return 1; },
        clearInterval() {}
    });
    const input = { nodeType: 1, matches() { return true; }, disabled: false, readOnly: false };

    window.scheduleProactiveChat();
    const firstId = state.proactiveChatTimer;
    assert.equal(timers.get(firstId).ms, 45000);

    // 15s remain when typing starts: the armed timer is kept, not restarted from a full interval.
    now += 30000;
    docListeners.get('input')({ target: input });
    assert.equal(state.proactiveChatTimer, firstId);
    assert.equal(timers.size, 1);

    // At the original deadline the tick defers to 30s after the input instead of speaking.
    now += 15000;
    const { fn } = timers.get(firstId);
    timers.delete(firstId);
    await fn();
    const deferred = timers.get(state.proactiveChatTimer);
    assert.ok(deferred, 'tick must re-arm for the rest of the input window');
    assert.equal(deferred.ms, 15000);
});


test('reconnect reports the same live consent a settings save does', () => {
    const websocketSource = fs.readFileSync(path.join(__dirname, 'app/app-websocket.js'), 'utf8');
    const start = websocketSource.indexOf('    function syncProactiveVisionConsent(');
    const end = websocketSource.indexOf('    function ensureWebSocketOpen(', start);
    const run = (local, appSettings) => {
        const sent = [];
        const state = {
            proactiveVisionEnabled: local,
            socket: { readyState: 1, send(raw) { sent.push(JSON.parse(raw).enabled); } },
        };
        const mod = {};
        vm.runInNewContext(websocketSource.slice(start, end), {
            window: { appSettings }, S: state, mod, WebSocket: { OPEN: 1 }, console: { warn() {} },
        });
        mod.syncProactiveVisionConsent();
        return sent;
    };
    // app-settings owns the rule (an unseen revocation from another window wins).
    assert.deepEqual(run(true, { visionConsentForBackend: () => false }), [false]);
    assert.deepEqual(run(true, { visionConsentForBackend: () => true }), [true]);
    // Without app-settings, or with an unknown local value, behave as before.
    assert.deepEqual(run(true, undefined), [true]);
    assert.deepEqual(run(false, undefined), [false]);
    assert.deepEqual(run(undefined, { visionConsentForBackend: () => true }), []);
});
