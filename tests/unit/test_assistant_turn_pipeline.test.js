'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const { readWebSocketSource, handlerBody } = require('../support/websocket-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const APP_MUSIC_DISPATCH_PATH = path.join(ROOT, 'static', 'app', 'app-music-dispatch.js');
const APP_BUTTONS_PATH = path.join(ROOT, 'static', 'app', 'app-buttons.js');
const APP_CHARACTER_PATH = path.join(ROOT, 'static', 'app', 'app-character.js');
const TEXT_UTILS_PATH = path.join(ROOT, 'static', 'app', 'app-chat-text-utils.js');
const ADAPTER_PATH = path.join(ROOT, 'static', 'app', 'app-chat-adapter.js');
const { chatHostContext, runMigratedPartInContext } = require(path.join(ROOT, 'static', 'app-part-test-utils.cjs'));

const APP_MUSIC_DISPATCH_SOURCE = flatDomainScript(APP_MUSIC_DISPATCH_PATH);
const APP_BUTTONS_SOURCE = flatDomainScript(APP_BUTTONS_PATH, { preserveSource: true });
const APP_CHARACTER_SOURCE = flatDomainScript(APP_CHARACTER_PATH, { preserveSource: true });
const APP_WEBSOCKET_SOURCE = readWebSocketSource();
const TEXT_UTILS_SOURCE = flatDomainScript(TEXT_UTILS_PATH);
const ADAPTER_SOURCE = flatDomainScript(ADAPTER_PATH);

const ALL_16_STREAMING_GLOBALS = [
    '_assistantReplyQueue',
    '_assistantReplyVersion',
    '_realisticProcessingOwner',
    '_isProcessingRealisticQueue',
    '_assistantReplyBuffer',
    '_assistantTurnFullText',
    '_assistantTurnEndSealed',
    'currentAssistantMessage',
    'currentTurnAssistantBubbles',
    'currentTurnAssistantAttachments',
    '_pendingMusicCommand',
    '_turnIsStructured',
    '_structuredAssistantStreaming',
    '_assistantTurnSpokenText',
    '_assistantTurnSpokenSplit',
    '_nekoAssistantTurnId',
];

function createPipelineHarness(options = {}) {
    const messages = [];
    const subtitleUpdates = [];
    const structuredMarks = [];
    const captionEvents = [];
    const idleEvents = [];
    const addedListeners = {};
    const warnings = [];
    const timers = new Map();
    let nextTimerId = 1;
    let fakeNow = options.startNow || 100000;

    const host = {
        getState() {
            return { messages: messages.map((m) => Object.assign({}, m)) };
        },
        appendMessage(msg) {
            messages.push(Object.assign({}, msg));
            return msg;
        },
        updateMessage(id, patch) {
            const idx = messages.findIndex((m) => m.id === id);
            if (idx < 0) return null;
            messages[idx] = Object.assign({}, messages[idx], patch);
            return messages[idx];
        },
        removeMessage(id) {
            const idx = messages.findIndex((m) => m.id === id);
            if (idx >= 0) messages.splice(idx, 1);
        },
        setViewProps() {},
        openWindow() {},
    };

    const windowObj = Object.assign({
        location: { pathname: options.pathname || '/' },
        __NEKO_MULTI_WINDOW__: Boolean(options.multiWindow),
        mergeMessagesEnabled: options.mergeMessages === true,
        appState: { mergeMessagesEnabled: options.mergeMessages === true },
        reactChatWindowHost: options.hostReady === false ? null : host,
        updateSubtitleStreamingText(text) {
            subtitleUpdates.push(text);
        },
        markSubtitleStructured() {
            structuredMarks.push(true);
        },
        beginSubtitleTurn() {},
        addEventListener(name, fn) {
            addedListeners[name] = addedListeners[name] || [];
            addedListeners[name].push(fn);
        },
        removeEventListener(name, fn) {
            if (!addedListeners[name]) return;
            addedListeners[name] = addedListeners[name].filter((f) => f !== fn);
        },
        dispatchEvent(evt) {
            if (!evt) return true;
            if (evt.type === 'neko-compact-caption-update') {
                captionEvents.push(evt.detail);
            } else if (evt.type === 'neko-realistic-queue-idle') {
                idleEvents.push(true);
            }
            const listeners = addedListeners[evt.type] || [];
            for (const fn of listeners) {
                try { fn(evt); } catch (_) {}
            }
            return true;
        },
        t(key, fallback) {
            return typeof fallback === 'string' ? fallback : key;
        },
    }, options.preloadedWindow || {});
    windowObj.window = windowObj;

    const FakeDate = class extends Date {
        static now() {
            return fakeNow;
        }
    };

    const context = {
        window: windowObj,
        document: {
            readyState: 'complete',
            body: { classList: { add() {} } },
            getElementById() { return null; },
            addEventListener() {},
        },
        localStorage: { getItem() { return null; } },
        CustomEvent: class CustomEvent {
            constructor(type, init) {
                this.type = type;
                this.detail = init && init.detail;
            }
        },
        Event: class Event {
            constructor(type) { this.type = type; }
        },
        console: {
            log() {},
            warn(...args) { warnings.push(args); },
            error() {},
        },
        setTimeout(fn, delay) {
            const id = nextTimerId++;
            timers.set(id, { fn, delay: Number(delay) || 0, dueAt: fakeNow + (Number(delay) || 0) });
            return id;
        },
        clearTimeout(id) {
            timers.delete(id);
        },
        setInterval() { return 1; },
        clearInterval() {},
        fetch: options.fetch || (async () => ({ ok: true, json: async () => ({}) })),
        Date: FakeDate,
    };
    if (options.disableWeakSet === true) {
        context.WeakSet = undefined;
    }
    if (options.disableSet === true) {
        context.Set = undefined;
    }

    vm.createContext(context);
    if (options.loadTextUtils !== false) {
        vm.runInContext(TEXT_UTILS_SOURCE, context, { filename: 'app-chat-text-utils.js' });
    }
    if (options.loadAppChat !== false) {
        vm.runInContext(APP_MUSIC_DISPATCH_SOURCE, context, { filename: 'app-music-dispatch.js' });
    }
    if (options.loadAdapter !== false) {
        vm.runInContext(ADAPTER_SOURCE, context, { filename: 'app-chat-adapter.js' });
    }

    async function advanceTime(ms) {
        fakeNow += ms;
        const ready = [];
        for (const [id, entry] of timers.entries()) {
            if (entry.dueAt <= fakeNow) {
                ready.push([id, entry]);
            }
        }
        for (const [id, entry] of ready) {
            timers.delete(id);
            entry.fn();
            await new Promise((resolve) => setImmediate(resolve));
        }
    }

    function flushMicrotasks() {
        return new Promise((resolve) => setImmediate(resolve));
    }

    return {
        window: windowObj,
        context,
        host,
        messages,
        subtitleUpdates,
        structuredMarks,
        captionEvents,
        idleEvents,
        addedListeners,
        warnings,
        timers,
        advanceTime,
        flushMicrotasks,
        loadAdapter() {
            if (!windowObj.appChatTextUtils) {
                vm.runInContext(TEXT_UTILS_SOURCE, context, { filename: 'app-chat-text-utils.js' });
            }
            vm.runInContext(ADAPTER_SOURCE, context, { filename: 'app-chat-adapter.js' });
        },
    };
}

test('all 16 external streaming globals install bidirectional Object.defineProperty shims and preserve pre-load seeds', () => {
    const preQueue = [{ text: 'seeded', turnId: 'pre-turn' }];
    const h = createPipelineHarness({
        preloadedWindow: {
            _assistantReplyQueue: preQueue,
            _assistantReplyVersion: 5,
            _nekoAssistantTurnId: 'pre-turn',
            _turnIsStructured: true,
        },
    });
    const pipeline = h.window.AssistantTurnPipeline;
    assert.ok(pipeline, 'window.AssistantTurnPipeline must be exposed');

    // Verify every one of the 16 globals is an accessor shim
    for (const name of ALL_16_STREAMING_GLOBALS) {
        const desc = Object.getOwnPropertyDescriptor(h.window, name);
        assert.ok(desc, `missing descriptor for window.${name}`);
        assert.equal(typeof desc.get, 'function', `window.${name} must have a getter`);
        assert.equal(typeof desc.set, 'function', `window.${name} must have a setter`);
        assert.equal(desc.configurable, false, `window.${name} must be non-configurable so sloppy delete cannot detach shim`);
    }

    // Pre-load values were seeded, not clobbered
    assert.equal(h.window._assistantReplyQueue, preQueue, 'pre-loaded queue array reference preserved');
    assert.equal(h.window._assistantReplyVersion, 5);
    assert.equal(h.window._nekoAssistantTurnId, 'pre-turn');
    assert.equal(h.window._turnIsStructured, true);
    assert.equal(pipeline.getSnapshot().version, 5);
    assert.equal(pipeline.getSnapshot().turnId, 'pre-turn');
    assert.equal(pipeline.getSnapshot().isStructured, true);
    assert.equal(pipeline.getSnapshot().queueLength, 1);

    // Bidirectional writes through window.* reflect in getSnapshot()
    const fakeBubble = { dataset: { reactChatMessageId: 'msg-b1' } };
    const fakeAttachment = { id: 'att-1' };
    h.window._assistantReplyQueue = [{ text: 'q1', turnId: 't-bidi' }];
    h.window._assistantReplyVersion = 9;
    h.window._realisticProcessingOwner = 'owner-9';
    h.window._isProcessingRealisticQueue = true;
    h.window._assistantReplyBuffer = 'buf-tail';
    h.window._assistantTurnFullText = 'full-text';
    h.window._assistantTurnEndSealed = true;
    h.window.currentAssistantMessage = fakeBubble;
    h.window.currentTurnAssistantBubbles = [fakeBubble];
    h.window.currentTurnAssistantAttachments = [fakeAttachment];
    h.window._pendingMusicCommand = '[play_music:part';
    h.window._turnIsStructured = true;
    h.window._structuredAssistantStreaming = true;
    h.window._assistantTurnSpokenText = 'spoken-summary';
    h.window._assistantTurnSpokenSplit = true;
    h.window._nekoAssistantTurnId = 't-bidi';

    const snap = pipeline.getSnapshot();
    assert.equal(snap.queueLength, 1);
    assert.equal(snap.version, 9);
    assert.equal(h.window._realisticProcessingOwner, 'owner-9');
    assert.equal(snap.isProcessingQueue, true);
    assert.equal(snap.buffer, 'buf-tail');
    assert.equal(snap.fullText, 'full-text');
    assert.equal(snap.endSealed, true);
    assert.equal(snap.activeBubbleId, 'msg-b1');
    assert.deepEqual(Array.from(snap.turnBubbleIds), ['msg-b1']);
    assert.equal(snap.turnAttachments.length, 1);
    assert.equal(snap.pendingMusicCommand, '[play_music:part');
    assert.equal(snap.isStructured, true);
    assert.equal(snap.structuredStreaming, true);
    assert.equal(snap.spokenText, 'spoken-summary');
    assert.equal(snap.spokenSplit, true);
    assert.equal(snap.turnId, 't-bidi');
    assert.equal(pipeline.getSpokenText(), 'spoken-summary');

    // Pipeline reset atomically clears all 16 globals and increments version
    pipeline.reset('manual');
    assert.equal(h.window._assistantReplyVersion, 10);
    assert.equal(h.window._assistantReplyQueue.length, 0);
    assert.equal(h.window._realisticProcessingOwner, null);
    assert.equal(h.window._isProcessingRealisticQueue, false);
    assert.equal(h.window._assistantReplyBuffer, '');
    assert.equal(h.window._assistantTurnFullText, '');
    assert.equal(h.window._assistantTurnEndSealed, false);
    assert.equal(h.window.currentAssistantMessage, null);
    assert.equal(h.window.currentTurnAssistantBubbles.length, 0);
    assert.equal(h.window.currentTurnAssistantAttachments.length, 0);
    assert.equal(h.window._pendingMusicCommand, '');
    assert.equal(h.window._turnIsStructured, false);
    assert.equal(h.window._structuredAssistantStreaming, false);
    assert.equal(h.window._assistantTurnSpokenText, '');
    assert.equal(h.window._assistantTurnSpokenSplit, false);
    assert.equal(h.window._nekoAssistantTurnId, null);
    assert.equal(pipeline.isInFlight(), false);
    assert.equal(pipeline.getSnapshot().phase, 'idle');
});

test('array global shims return live internal array references so in-place .push() is never swallowed', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    pipeline.beginTurn({ turnId: 'turn-live-array' });

    // Strict reference identity (not a .slice() copy)
    assert.strictEqual(h.window._assistantReplyQueue, h.window._assistantReplyQueue);
    assert.strictEqual(h.window.currentTurnAssistantBubbles, h.window.currentTurnAssistantBubbles);
    assert.strictEqual(h.window.currentTurnAssistantAttachments, h.window.currentTurnAssistantAttachments);

    // Simulate app-websocket.js:1984 in-place push + processRealisticQueue
    h.window._assistantReplyQueue.push({
        text: 'Buffered final sentence.',
        turnId: 'turn-live-array',
    });
    assert.equal(pipeline.getSnapshot().queueLength, 1);

    await h.window.processRealisticQueue(h.window._assistantReplyVersion);
    assert.equal(h.messages.length, 1, 'in-place .push() sentence must be delivered, not swallowed');
    assert.equal(h.messages[0].blocks[0].text, 'Buffered final sentence.');
    assert.equal(h.messages[0].turnId, 'turn-live-array');

    // Simulate app-proactive.js:2269 in-place attachment push
    const imgBubble = { id: 'proactive-img-1' };
    h.window.currentTurnAssistantAttachments.push(imgBubble);
    assert.equal(pipeline.getSnapshot().turnAttachments.length, 1);
    assert.equal(h.window.currentTurnAssistantAttachments[0], imgBubble);

    // Simulate app-character.js snapshot & rollback
    const saved = {
        currentAssistantMessage: h.window.currentAssistantMessage,
        _assistantTurnFullText: 'saved full text',
        _assistantTurnEndSealed: true,
        currentTurnAssistantBubbles: h.window.currentTurnAssistantBubbles.slice(),
        currentTurnAssistantAttachments: h.window.currentTurnAssistantAttachments.slice(),
    };
    pipeline.reset('character-switch');
    assert.equal(h.window.currentTurnAssistantBubbles.length, 0);
    assert.equal(h.window.currentTurnAssistantAttachments.length, 0);

    // Rollback after failed switch
    h.window.currentAssistantMessage = saved.currentAssistantMessage;
    h.window._assistantTurnFullText = saved._assistantTurnFullText;
    h.window._assistantTurnEndSealed = saved._assistantTurnEndSealed;
    h.window.currentTurnAssistantBubbles = saved.currentTurnAssistantBubbles;
    h.window.currentTurnAssistantAttachments = saved.currentTurnAssistantAttachments;

    const restored = pipeline.getSnapshot();
    assert.equal(restored.fullText, 'saved full text');
    assert.equal(restored.endSealed, true);
    assert.equal(restored.turnBubbleIds.length, 1);
    assert.equal(restored.turnAttachments.length, 1);
});

test('structured streaming syncs window._turnIsStructured and window._structuredAssistantStreaming bidirectionally', () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    pipeline.beginTurn({ turnId: 'turn-struct' });

    assert.equal(h.window._turnIsStructured, false);
    assert.equal(h.window._structuredAssistantStreaming, false);

    // Markdown code block triggers structured detection
    pipeline.ingestTextChunk('Here is code:\n```js\nconst x = 1;\n```\n', { isNewMessage: false });

    // External VRM motion bridge reads window._turnIsStructured directly
    assert.equal(h.window._turnIsStructured, true);
    assert.equal(h.window._structuredAssistantStreaming, true);
    assert.equal(pipeline.getSnapshot().isStructured, true);
    assert.equal(pipeline.getSnapshot().structuredStreaming, true);
    assert.ok(h.structuredMarks.length >= 1);

    // sealTurnEnd drops structured buffer and clears _structuredAssistantStreaming
    pipeline.sealTurnEnd('turn-struct');
    assert.equal(h.window._structuredAssistantStreaming, false);
    assert.equal(h.window._assistantTurnEndSealed, true);
    assert.equal(h.window._assistantReplyBuffer, '');
    assert.equal(pipeline.getSnapshot().phase, 'sealed');
    assert.equal(pipeline.isInFlight(), false);
});

test('character-switch reset x3 mid-stream cancels whenDrained immediately, blocks ghost bubbles, and drops stale chunks', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    const events = [];
    const unsubscribe = pipeline.subscribe((snap, evt) => {
        events.push({ type: evt.type, phase: snap.phase, version: snap.version, inFlight: snap.inFlight });
    });

    // Turn 1: enqueue 3 sentences (sentence 1 emits immediately, remaining wait on 2000ms timer)
    pipeline.beginTurn({ turnId: 'char-a-turn-1', requestId: 'req-1', source: 'ws' });
    const v1 = pipeline.getSnapshot().version;
    pipeline.ingestTextChunk('First sentence. Second sentence. Third sentence. [play_mu', {
        isNewMessage: false,
    });
    await h.flushMicrotasks();

    assert.equal(h.messages.length, 1, 'first sentence emits immediately');
    assert.equal(pipeline.isInFlight(), true);
    assert.equal(h.window._pendingMusicCommand, '[play_mu');

    // Wait for drain while queue is actively processing
    const drain1Promise = pipeline.whenDrained('char-a-turn-1');

    // Rapid character switch #1 mid-stream
    pipeline.reset('character-switch');
    const drain1Result = await drain1Promise;
    assert.equal(drain1Result.drained, false);
    assert.equal(drain1Result.cancelled, true);
    assert.equal(pipeline.isInFlight(), false);
    assert.equal(h.window._pendingMusicCommand, '');
    assert.equal(h.window._realisticProcessingOwner, null);

    // Stale chunk carrying old version is dropped
    const staleAccepted = pipeline.ingestTextChunk('Ghost from char A.', {
        isNewMessage: false,
        version: v1,
    });
    assert.equal(staleAccepted, false);

    // Rapid character switch #2 & #3
    pipeline.beginTurn({ turnId: 'char-b-turn-1' });
    pipeline.ingestTextChunk('Char B one. Char B two. Char B three.', { isNewMessage: false });
    await h.flushMicrotasks();
    const drain2Promise = pipeline.whenDrained();
    pipeline.reset('character-switch');
    const drain2Result = await drain2Promise;
    assert.equal(drain2Result.drained, false);
    assert.equal(drain2Result.cancelled, true);

    pipeline.beginTurn({ turnId: 'char-c-turn-1' });
    pipeline.ingestTextChunk('Char C one. Char C two. ', { isNewMessage: false });
    await h.flushMicrotasks();
    const drain3Promise = pipeline.whenDrained();
    pipeline.reset('character-switch');
    const drain3Result = await drain3Promise;
    assert.equal(drain3Result.drained, false);
    assert.equal(drain3Result.cancelled, true);

    const countAfterResets = h.messages.length;

    // Advance timers by 10 seconds — no ghost bubbles from any old processRealisticQueue loop
    await h.advanceTime(10000);
    assert.equal(h.messages.length, countAfterResets, 'old queue timers must not emit ghost bubbles after reset');
    assert.equal(pipeline.isInFlight(), false);
    assert.equal(pipeline.getSnapshot().phase, 'idle');

    unsubscribe();
    const eventCountBefore = events.length;
    pipeline.reset('manual');
    assert.equal(events.length, eventCountBefore, 'unsubscribe stops further notifications');
});

test('cross-chunk [play_music:...] command is stripped without leaking partial brackets and clears on reset', async () => {
    const h = createPipelineHarness({ mergeMessages: true });
    const pipeline = h.window.AssistantTurnPipeline;
    pipeline.beginTurn({ turnId: 'music-turn' });

    pipeline.ingestTextChunk('Playing a song! [play_', { isNewMessage: false });
    assert.equal(h.window._pendingMusicCommand, '[play_');
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].blocks[0].text, 'Playing a song!');

    pipeline.ingestTextChunk('music:{"name":"Starlight"', { isNewMessage: false });
    assert.equal(h.window._pendingMusicCommand, '[play_music:{"name":"Starlight"');

    pipeline.ingestTextChunk('}] Enjoy listening!', { isNewMessage: false });
    assert.equal(h.window._pendingMusicCommand, '');
    assert.equal(h.messages[0].blocks[0].text, 'Playing a song!  Enjoy listening!');

    // Mid-command reset must clear _pendingMusicCommand so next turn is clean
    pipeline.ingestTextChunk(' Next [play_music:unclosed', { isNewMessage: false });
    assert.ok(h.window._pendingMusicCommand.startsWith('[play_music:'));
    pipeline.reset('character-switch');
    assert.equal(h.window._pendingMusicCommand, '');

    pipeline.beginTurn({ turnId: 'after-music-reset' });
    pipeline.ingestTextChunk('Clean text only.', { isNewMessage: false });
    assert.equal(h.messages[h.messages.length - 1].blocks[0].text, 'Clean text only.');
});

test('whenDrained resolves on normal drain, flushNow, and cancels on external version bump', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;

    // Already drained resolves immediately
    const alreadyDrained = await pipeline.whenDrained();
    assert.equal(alreadyDrained.drained, true);
    assert.equal(alreadyDrained.cancelled, false);

    // Normal drain after timer advance (trailing space closes sentence 2 in realistic splitter)
    pipeline.beginTurn({ turnId: 'turn-drain' });
    pipeline.ingestTextChunk('Sentence one. Sentence two. ', { isNewMessage: false });
    await h.flushMicrotasks();
    assert.equal(h.messages.length, 1);

    let settled = null;
    const drainPromise = pipeline.whenDrained('turn-drain').then((res) => { settled = res; return res; });
    await h.flushMicrotasks();
    assert.equal(settled, null, 'must remain pending while second sentence is still queued');

    await h.advanceTime(2500);
    const drainResult = await drainPromise;
    assert.equal(drainResult.drained, true);
    assert.equal(drainResult.cancelled, false);
    assert.equal(h.messages.length, 2);

    // flushNow drains synchronously and wakes waiter with drained: true
    pipeline.beginTurn({ turnId: 'turn-flush' });
    pipeline.ingestTextChunk('Flush A. Flush B. ', { isNewMessage: false });
    await h.flushMicrotasks();
    const flushWaiter = pipeline.whenDrained('turn-flush');
    pipeline.flushNow();
    const flushResult = await flushWaiter;
    assert.equal(flushResult.drained, true);
    assert.equal(flushResult.cancelled, false);
    assert.equal(h.messages.length, 4);

    // External legacy version bump wakes waiter with cancelled: true
    pipeline.beginTurn({ turnId: 'turn-legacy-cancel' });
    pipeline.ingestTextChunk('Cancel A. Cancel B. ', { isNewMessage: false });
    await h.flushMicrotasks();
    const legacyWaiter = pipeline.whenDrained('turn-legacy-cancel');
    h.window._assistantReplyVersion = h.window._assistantReplyVersion + 1;
    const legacyResult = await legacyWaiter;
    assert.equal(legacyResult.drained, false);
    assert.equal(legacyResult.cancelled, true);

    // Requesting whenDrained for a mismatched turnId resolves cancelled immediately
    pipeline.beginTurn({ turnId: 'turn-current' });
    const mismatchResult = await pipeline.whenDrained('turn-old');
    assert.equal(mismatchResult.drained, false);
    assert.equal(mismatchResult.cancelled, true);
});

test('split app-music-dispatch.js and app-chat-adapter.js preserve all live symbols and standalone music dispatch', async () => {
    const fetchedUrls = [];
    const unlocked = [];
    const playedTracks = [];

    const h = createPipelineHarness({
        loadAdapter: false,
        loadTextUtils: false,
        preloadedWindow: {
            // Deliberately omit appState to prove zero load-time dependency on appState/adapter
            appState: undefined,
            unlockAchievement: async (id) => { unlocked.push(id); },
            sendMusicMessage: async () => true,
            sendMusicMessageDetailed: async (track, autoplay, opts) => {
                playedTracks.push({ track, autoplay, opts });
                return { ok: true, reason: '', canTryNextCandidate: false };
            },
        },
        fetch: async (url) => {
            fetchedUrls.push(url);
            return {
                ok: true,
                json: async () => ({ '主人': { '昵称': '星辉, 副称', '档案名': '测试主人' } }),
            };
        },
    });

    assert.equal(h.window.AssistantTurnPipeline, undefined);
    assert.equal(h.window._musicSearchEpoch, 0);
    assert.ok(h.window.appMusicDispatch);

    // Music dispatch works standalone without adapter (both immediate path and queued cancellation)
    const musicRes = await h.window.dispatchMusicPlayDetailed({ url: 'https://example.com/a.mp3', name: 'A' });
    assert.equal(musicRes.ok, true);
    assert.equal(playedTracks.length, 1);
    assert.equal(await h.window.dispatchMusicPlay({ url: 'https://example.com/b.mp3', name: 'B' }), true);
    assert.equal(playedTracks.length, 2);

    const savedSend = h.window.sendMusicMessage;
    h.window.sendMusicMessage = null;
    const queuedPromise = h.window.dispatchMusicPlayDetailed({ url: 'https://example.com/c.mp3', name: 'C' });
    assert.equal(h.window.cancelQueuedMusicDispatch(), true);
    const cancelledMusic = await queuedPromise;
    assert.equal(cancelledMusic.ok, false);
    assert.equal(cancelledMusic.reason, 'superseded');
    h.window.sendMusicMessage = savedSend;

    // Loading app-chat-adapter.js merges remaining live appChat symbols without overwriting music exports
    h.window.mergeMessagesEnabled = true;
    h.loadAdapter();
    assert.ok(h.window.AssistantTurnPipeline);
    assert.equal(typeof h.window.getCurrentTimeString, 'function');
    assert.match(h.window.getCurrentTimeString(), /^\d{2}:\d{2}:\d{2}$/);
    assert.equal(typeof h.window.appChat.dispatchMusicPlay, 'function');

    // ensureUserDisplayName reads the stored nickname
    const name = await h.window.appChat.ensureUserDisplayName();
    assert.equal(name, '星辉');
    assert.deepEqual(fetchedUrls, ['/api/characters']);

    // Achievement tracking works after adapter merge
    assert.equal(h.window.appChat.isFirstUserInput(), true);
    assert.equal(h.window.appChat.isFirstAIResponse(), true);
    h.window.appChat.markFirstUserInput();
    assert.equal(h.window.appChat.isFirstUserInput(), false);
    h.window.appChat.markAssistantVisibleResponse();
    await h.flushMicrotasks();
    assert.equal(h.window.appChat.isFirstAIResponse(), false);
    assert.deepEqual(unlocked, ['ACH_FIRST_DIALOGUE']);

    assert.equal(h.window.appChat.appendMessage('hello after adapter load', 'assistant', true), true);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].blocks[0].text, 'hello after adapter load');
});

test('avatar update events are registered once (no duplicate listeners from app-chat.js) and direct/yui-guide calls never fabricate turnId', () => {
    const h = createPipelineHarness({ mergeMessages: true });

    // Only app-chat-adapter.js registers avatar refresh listeners (1 each, not 2)
    assert.equal((h.addedListeners['chat-avatar-preview-updated'] || []).length, 1);
    assert.equal((h.addedListeners['chat-avatar-preview-cleared'] || []).length, 1);
    assert.equal((h.addedListeners['neko:tutorial-chat-identity-changed'] || []).length, 1);
    assert.equal((h.addedListeners['chat-avatar-display-updated'] || []).length, 1);

    // Exercise the REAL React chat host appendMessage path (geometry-and-messages + message-bundle-actions-and-prompts)
    // while an active assistant turnId is set on the pipeline: yui-guide- direct host calls must NOT inherit/fabricate turnId.
    const realHostI = {
        _sortKeySeq: 0,
        state: { messages: [], _galgameRequestSeq: 0 },
        renderWindow() {},
        isCatLocalChatActive() { return false; },
    };
    const hostWin = {
        appState: { lanlan_name: 'Neko' },
        _nekoAssistantTurnId: 'active-real-turn',
        addEventListener() {},
        dispatchEvent() { return true; },
    };
    hostWin.window = hostWin;
    const hostCtx = vm.createContext({
        window: hostWin,
        console: { log() {}, warn() {}, error() {} },
        Date,
        document: { addEventListener() {}, documentElement: { dataset: {} } },
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        setTimeout() { return 1; },
        clearTimeout() {},
    });
    chatHostContext(hostCtx, realHostI);
    runMigratedPartInContext('static/app/app-react-chat-window/geometry-and-messages.js', hostCtx, { repoRoot: ROOT }).initGeometryAndMessages();
    runMigratedPartInContext('static/app/app-react-chat-window/message-bundle-actions-and-prompts.js', hostCtx, { repoRoot: ROOT }).initMessageBundleActionsAndPrompts();
    realHostI.renderWindow = () => {};
    realHostI.appendMessage({
        id: 'yui-guide-step-1',
        role: 'assistant',
        author: 'Yui',
        blocks: [{ type: 'text', text: 'Welcome!' }],
        status: 'streaming',
    });
    assert.equal(realHostI.state.messages.length, 1);
    assert.equal(realHostI.state.messages[0].id, 'yui-guide-step-1');
    assert.equal(realHostI.state.messages[0].turnId, undefined);

    // Calling adapter appendMessage without setting turnId also leaves turnId undefined
    assert.equal(h.window._nekoAssistantTurnId, null);
    h.window.appendMessage('No turn id message', 'assistant', true);
    assert.equal(h.messages[0].turnId, undefined);
});

test('legacy global write counter tracks external writes only and dev warnings stay gated off by default', () => {
    const h = createPipelineHarness({ mergeMessages: true });
    const pipeline = h.window.AssistantTurnPipeline;

    // Internal pipeline operations must NOT increment legacy write counts
    pipeline.beginTurn({ turnId: 'turn-clean' });
    pipeline.ingestTextChunk('Internal text.', { isNewMessage: false });
    pipeline.sealTurnEnd('turn-clean');
    assert.deepEqual(Object.keys(pipeline.getLegacyGlobalWriteCounts()), []);
    assert.equal(h.warnings.length, 0);

    // External legacy write increments count without noisy console.warn by default
    h.window._assistantTurnFullText = 'external override';
    assert.equal(pipeline.getLegacyGlobalWriteCounts()._assistantTurnFullText, 1);
    assert.equal(h.warnings.length, 0);

    // Enabling dev warn emits structured console.warn on external legacy write
    h.window.__NEKO_PIPELINE_DEV_WARN__ = true;
    h.window._turnIsStructured = true;
    assert.equal(pipeline.getLegacyGlobalWriteCounts()._turnIsStructured, 1);
    assert.equal(h.warnings.length, 1);
    assert.match(String(h.warnings[0][0]), /legacy global write/);
});

test('sealTurnEnd flushes buffered realistic tail into draining phase and ingestSpokenStreamText syncs spoken globals', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;

    pipeline.beginTurn({ turnId: 'turn-seal-tail', requestId: 'req-seal' });
    // Sentence 1 emits immediately; trailing sentence without trailing space remains buffered
    pipeline.ingestTextChunk('Opening line. Buffered tail.', { isNewMessage: false });
    await h.flushMicrotasks();
    assert.equal(h.messages.length, 1);
    assert.equal(h.window._assistantReplyBuffer, ' Buffered tail.');

    pipeline.sealTurnEnd('turn-seal-tail');
    assert.equal(h.window._assistantTurnEndSealed, true);
    assert.equal(h.window._assistantReplyBuffer, '');
    assert.equal(pipeline.getSnapshot().phase, 'draining');
    assert.equal(pipeline.isInFlight(), true);

    const drainAfterSeal = pipeline.whenDrained('turn-seal-tail');
    await h.advanceTime(2500);
    const sealDrainResult = await drainAfterSeal;
    assert.equal(sealDrainResult.drained, true);
    assert.equal(sealDrainResult.cancelled, false);
    assert.equal(h.messages.length, 2);
    assert.equal(h.messages[1].blocks[0].text, 'Buffered tail.');
    assert.equal(h.messages[0].status, 'sent', 'earlier bubble must be finalized on sealTurnEnd');
    assert.equal(h.messages[1].status, 'sent', 'post-seal tail bubble must exit streaming status');
    assert.equal(pipeline.getSnapshot().phase, 'sealed');
    assert.equal(pipeline.isInFlight(), false);

    // Spoken stream text updates _assistantTurnSpokenText / _assistantTurnSpokenSplit / subtitles / captions
    pipeline.beginTurn({ turnId: 'turn-spoken-api' });
    pipeline.ingestSpokenStreamText('Spoken part one', 'turn-spoken-api', { isNewMessage: true });
    pipeline.ingestSpokenStreamText('and part two', 'turn-spoken-api', { ttsCutover: true });
    assert.equal(h.window._assistantTurnSpokenSplit, true);
    assert.equal(h.window._assistantTurnSpokenText, 'Spoken part one and part two');
    assert.equal(pipeline.getSpokenText(), 'Spoken part one and part two');
    assert.equal(h.subtitleUpdates[h.subtitleUpdates.length - 1], 'Spoken part one and part two');
    assert.equal(h.captionEvents[h.captionEvents.length - 1].text, 'Spoken part one and part two');
});

test('failed character switch rollback restores turnId and compact captions without reviving cancelled queue work', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;

    // Simulate active turn on old socket (S.assistantTurnId + _nekoAssistantTurnId)
    h.window.appState.assistantTurnId = 'turn-old-socket';
    h.window._nekoAssistantTurnId = 'turn-old-socket';
    h.window.appendMessage('First sentence. Queued second sentence. ', 'assistant', true);
    await h.flushMicrotasks();
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].turnId, 'turn-old-socket');

    // Waiter on the cancelled realistic queue
    const cancelledWaiter = pipeline.whenDrained('turn-old-socket');

    // Step 1: emitAssistantSpeechCancel('character_switch') clears S.assistantTurnId BEFORE
    // _resetReactChatSwitchState() runs (app-character.js:1097 -> 521 -> 1472)
    h.window.appState.assistantTurnId = null;

    // Step 2: app-character.js snapshots only the 5 display fields
    const previousChatTurnState = {
        currentAssistantMessage: h.window.currentAssistantMessage,
        _assistantTurnFullText: h.window._assistantTurnFullText,
        _assistantTurnEndSealed: Boolean(h.window._assistantTurnEndSealed),
        currentTurnAssistantBubbles: h.window.currentTurnAssistantBubbles.slice(),
        currentTurnAssistantAttachments: h.window.currentTurnAssistantAttachments.slice(),
    };

    // Step 3: app-character.js runs pre-switch reset & global clear (app-character.js:1471-1487)
    h.window._resetReactChatSwitchState();
    h.window.currentAssistantMessage = null;
    h.window._assistantTurnFullText = '';
    h.window._assistantTurnEndSealed = false;
    h.window.currentTurnAssistantBubbles = [];
    h.window.currentTurnAssistantAttachments = [];
    h.window._assistantReplyQueue = [];
    h.window._assistantReplyBuffer = '';
    h.window._pendingMusicCommand = '';
    h.window._assistantReplyVersion = (h.window._assistantReplyVersion || 0) + 1;
    h.window._isProcessingRealisticQueue = false;
    assert.equal(h.window._nekoAssistantTurnId, null);
    const waiterRes = await cancelledWaiter;
    assert.equal(waiterRes.drained, false);
    assert.equal(waiterRes.cancelled, true);

    // Step 4: switch fails before socket teardown -> app-character.js rolls back only the 5 fields
    h.window.currentAssistantMessage = previousChatTurnState.currentAssistantMessage;
    h.window._assistantTurnFullText = previousChatTurnState._assistantTurnFullText;
    h.window._assistantTurnEndSealed = previousChatTurnState._assistantTurnEndSealed;
    h.window.currentTurnAssistantBubbles = previousChatTurnState.currentTurnAssistantBubbles;
    h.window.currentTurnAssistantAttachments = previousChatTurnState.currentTurnAssistantAttachments;

    // turnId is restored even though emitAssistantSpeechCancel already set appState.assistantTurnId = null
    assert.equal(h.window._nekoAssistantTurnId, 'turn-old-socket');
    assert.equal(h.window._assistantReplyQueue.length, 0);

    // Advance timers: cancelled second sentence from before switch must NOT revive
    await h.advanceTime(5000);
    assert.equal(h.messages.length, 1, 'cancelled queue work must not revive after rollback');

    // Continuation chunk from old socket still updates compact captions and tags turnId
    const captionsBefore = h.captionEvents.length;
    h.window.appendMessage('Resumed continuation. ', 'assistant', false);
    await h.flushMicrotasks();
    assert.ok(h.captionEvents.length > captionsBefore, 'compact captions must keep updating after failed-switch rollback');
    assert.equal(h.captionEvents[h.captionEvents.length - 1].turnId, 'turn-old-socket');
    assert.equal(h.messages[h.messages.length - 1].turnId, 'turn-old-socket');

    // Negative check 1: after a SUCCEEDED switch (no rollback), stale turn-end / unrelated global writes
    // MUST NOT resurrect old turnId even before neko-character-switch-settled fires (cloud-pr-review R2 #1)
    h.window.appState.assistantTurnId = null;
    h.window._resetReactChatSwitchState();
    h.window.currentAssistantMessage = null;
    h.window._assistantTurnFullText = '';
    h.window._assistantTurnEndSealed = false;
    h.window.currentTurnAssistantBubbles = [];
    h.window.currentTurnAssistantAttachments = [];
    h.window._assistantTurnEndSealed = true;
    assert.equal(h.window._nekoAssistantTurnId, null, 'turn_end seal after succeeded switch must not resurrect old turnId');
    h.window._assistantTurnFullText = 'brand new unrelated text';
    h.window.currentAssistantMessage = { dataset: { reactChatMessageId: 'unrelated-msg' } };
    h.window.currentTurnAssistantBubbles = [{ dataset: { reactChatMessageId: 'unrelated-msg' } }];
    assert.equal(h.window._nekoAssistantTurnId, null, 'unrelated legacy writes after succeeded switch must not resurrect old turnId');

    // Negative check 2: neko-character-switch-settled clears any unconsumed suspended snapshot
    h.window._nekoAssistantTurnId = 'turn-settled-check';
    const bubbleBeforeSettle = h.window.currentAssistantMessage;
    h.window._resetReactChatSwitchState();
    h.window.dispatchEvent(new h.context.Event('neko-character-switch-settled'));
    h.window.currentAssistantMessage = bubbleBeforeSettle;
    assert.equal(h.window._nekoAssistantTurnId, null, 'neko-character-switch-settled must discard suspended switch snapshot');

    // Negative check 3: if a DIFFERENT new turn is already active on appState, rollback must NOT resurrect stale turnId
    h.window._nekoAssistantTurnId = 'turn-before-conflict';
    const bubbleBeforeConflict = h.window.currentAssistantMessage;
    h.window._resetReactChatSwitchState();
    h.window.appState.assistantTurnId = 'turn-new-character';
    h.window.currentAssistantMessage = bubbleBeforeConflict;
    assert.equal(h.window._nekoAssistantTurnId, null, 'conflicting active appState.assistantTurnId must block old turnId resurrection');
});

test('beginTurn version stays valid across isNewMessage:true first chunk and subsequent chunks for text and spoken streams', () => {
    const h = createPipelineHarness({ mergeMessages: true });
    const pipeline = h.window.AssistantTurnPipeline;

    // Text stream: capture V right after beginTurn(), pass { version: V, isNewMessage: true } on first chunk
    pipeline.beginTurn({ turnId: 'turn-ver-text' });
    const vText = pipeline.getSnapshot().version;
    assert.equal(
        pipeline.ingestTextChunk('Hello ', { version: vText, isNewMessage: true }),
        true,
        'first chunk with captured version and isNewMessage:true must succeed',
    );
    assert.equal(pipeline.getSnapshot().version, vText, 'first chunk must not self-invalidate turn version');
    assert.equal(
        pipeline.ingestTextChunk('world!', { version: vText, isNewMessage: false }),
        false,
    );
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].blocks[0].text, 'Hello world!');

    // Spoken stream: capture V right after beginTurn(), pass { version: V, isNewMessage: true } on first spoken chunk
    pipeline.beginTurn({ turnId: 'turn-ver-spoken' });
    const vSpoken = pipeline.getSnapshot().version;
    pipeline.ingestSpokenStreamText('Spoken part 1', 'turn-ver-spoken', { version: vSpoken, isNewMessage: true });
    assert.equal(pipeline.getSnapshot().version, vSpoken, 'first spoken chunk must not self-invalidate turn version');
    pipeline.ingestSpokenStreamText('part 2', 'turn-ver-spoken', { version: vSpoken, ttsCutover: true });
    assert.equal(h.window._assistantTurnSpokenText, 'Spoken part 1 part 2');

    // After reset(), old version vSpoken is genuinely invalidated and dropped
    pipeline.reset('character-switch');
    pipeline.ingestSpokenStreamText('stale spoken', 'turn-ver-spoken', { version: vSpoken });
    assert.equal(h.window._assistantTurnSpokenText, '');
    assert.equal(
        pipeline.ingestTextChunk('stale text', { version: vText, isNewMessage: false }),
        false,
    );
});

test('named whenDrained cancels after reset or null turnId clear while unnamed whenDrained still checks queue', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;

    // After reset(), current turnId is null -> whenDrained('turn-A') MUST report cancelled, not drained
    pipeline.beginTurn({ turnId: 'turn-A' });
    pipeline.reset('character-switch');
    const afterResetNamed = await pipeline.whenDrained('turn-A');
    assert.equal(afterResetNamed.drained, false);
    assert.equal(afterResetNamed.cancelled, true);

    // Unnamed whenDrained() still reflects empty queue
    const afterResetUnnamed = await pipeline.whenDrained();
    assert.equal(afterResetUnnamed.drained, true);
    assert.equal(afterResetUnnamed.cancelled, false);

    // Clearing window._nekoAssistantTurnId = null cancels registered named waiters, leaving unnamed waiter intact
    pipeline.beginTurn({ turnId: 'turn-B' });
    pipeline.ingestTextChunk('One. Two. ', { isNewMessage: false });
    await h.flushMicrotasks();
    const namedWaiter = pipeline.whenDrained('turn-B');
    const unnamedWaiter = pipeline.whenDrained();
    h.window._nekoAssistantTurnId = null;

    const namedRes = await namedWaiter;
    assert.equal(namedRes.drained, false);
    assert.equal(namedRes.cancelled, true);

    await h.advanceTime(2500);
    const unnamedRes = await unnamedWaiter;
    assert.equal(unnamedRes.drained, true);
    assert.equal(unnamedRes.cancelled, false);
});

test('synchronous reset inside bubble-created subscriber stops flushNow batch and prevents stale lastBubbleTime overwrite', async () => {
    // 1) flushNow() stops emitting remaining items and skips idle/flush notifications if subscriber calls reset()
    const h1 = createPipelineHarness({ mergeMessages: false, startNow: 500000 });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-flush-reset' });
    h1.window._assistantReplyQueue.push(
        { text: 'First queued.', turnId: 'turn-flush-reset' },
        { text: 'Second queued should drop.', turnId: 'turn-flush-reset' },
    );
    const events1 = [];
    let resetTriggered = false;
    p1.subscribe((snap, evt) => {
        events1.push(evt.type);
        if (!resetTriggered && evt.type === 'bubble-created') {
            resetTriggered = true;
            p1.reset('character-switch');
        }
    });
    const completed = p1.flushNow();
    assert.equal(completed, false);
    assert.equal(h1.messages.length, 1, 'second queued bubble must not be emitted after subscriber reset');
    assert.equal(h1.window.currentAssistantMessage, null, 'activeBubble must stay cleared after reset');
    assert.equal(h1.idleEvents.length, 0, 'invalidated flush batch must not emit neko-realistic-queue-idle');
    assert.equal(events1.includes('flush'), false, 'invalidated flush batch must not emit flush subscriber event');

    // 2) processRealisticQueue must not overwrite reset lastBubbleTime when subscriber resets in bubble-created
    const h2 = createPipelineHarness({ mergeMessages: false, startNow: 600000 });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-worker-reset' });
    let workerResetDone = false;
    p2.subscribe((_snap, evt) => {
        if (!workerResetDone && evt.type === 'bubble-created') {
            workerResetDone = true;
            p2.reset('character-switch');
        }
    });
    p2.ingestTextChunk('Trigger worker reset. Second sentence. ', { isNewMessage: false });
    await h2.flushMicrotasks();
    assert.equal(h2.window._lastBubbleTime, 0, 'stale worker must not overwrite cleared lastBubbleTime after reset');
});

test('structured conversion emits neko-realistic-queue-idle only when busy and reports createdVisibleBubble accurately across segments', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;

    // Segment 1: create 1 normal bubble + 1 queued sentence (queue is busy)
    pipeline.beginTurn({ turnId: 'turn-struct-seg' });
    pipeline.ingestTextChunk('Intro one. Queued two. ', { isNewMessage: false });
    await h.flushMicrotasks();
    assert.equal(h.messages.length, 1);
    assert.equal(h.idleEvents.length, 0);

    // Structured chunk arrives while realistic queue is busy -> clears queue, updates existing host message, and dispatches idle ONCE
    const upgradedMsgId = h.messages[0].id;
    const upgraded = pipeline.ingestTextChunk('```js\nconst a = 1;\n```\n', { isNewMessage: false });
    assert.equal(upgraded, false, 'upgrading existing bubble must report createdVisibleBubble=false');
    assert.equal(h.idleEvents.length, 1, 'busy-to-idle structured conversion must emit neko-realistic-queue-idle');
    assert.equal(h.messages.length, 1, 'structured upgrade must update the existing bubble in place');
    assert.equal(h.messages[0].id, upgradedMsgId, 'structured upgrade must preserve the existing message ID');
    const upgradedText = JSON.stringify(h.messages[0].blocks);
    assert.ok(upgradedText.includes('const a = 1;'), 'structured upgrade must actually write updated markdown to the host');

    // Subsequent structured chunk while queue is already idle must NOT emit duplicate idle event
    pipeline.ingestTextChunk('const b = 2;\n', { isNewMessage: false });
    assert.equal(h.idleEvents.length, 1, 'already-idle structured update must not re-emit neko-realistic-queue-idle');

    // Seal segment 1 (1 bubble exists), then start segment 2 directly with markdown -> must report createdVisibleBubble=true!
    pipeline.sealTurnEnd('turn-struct-seg');
    const createdInSeg2 = h.window.appendMessage('```py\nprint(1)\n```\n', 'assistant', true);
    assert.equal(createdInSeg2, true, 'first structured bubble in a new segment must report createdVisibleBubble=true');
});

test('controlled write entry points reject mismatched explicit turnId before mutating active turn state', () => {
    const h = createPipelineHarness({ mergeMessages: true });
    const pipeline = h.window.AssistantTurnPipeline;

    pipeline.beginTurn({ turnId: 'turn-B' });
    const vB = pipeline.getSnapshot().version;
    assert.equal(pipeline.ingestTextChunk('Turn B text.', { version: vB, turnId: 'turn-B' }), true);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].status, 'streaming');

    // Mismatched turnId on ingestTextChunk (direct, nested, or conflicting mixed fields) must be rejected without touching state
    assert.equal(pipeline.ingestTextChunk('Stale A', { version: vB, turnId: 'turn-A' }), false);
    assert.equal(pipeline.ingestTextChunk('Stale A snake', { version: vB, turn_id: 'turn-A' }), false);
    assert.equal(pipeline.ingestTextChunk('Stale A opt', { version: vB, options: { turn_id: 'turn-A' } }), false);
    assert.equal(
        pipeline.ingestTextChunk('Conflicting top+nested', { version: vB, turnId: 'turn-B', options: { turn_id: 'turn-A' } }),
        false,
        'matching top-level turnId with mismatched options.turn_id must be rejected',
    );
    assert.equal(
        pipeline.ingestTextChunk('Conflicting nested fields', { version: vB, options: { turnId: 'turn-B', turn_id: 'turn-A' } }),
        false,
        'conflicting options.turnId and options.turn_id must be rejected',
    );
    assert.equal(
        pipeline.ingestTextChunk('Conflicting top fields', { version: vB, turnId: 'turn-B', turn_id: 'turn-A' }),
        false,
        'conflicting top-level turnId and turn_id must be rejected',
    );
    assert.equal(h.window._assistantTurnFullText, 'Turn B text.');

    // Mismatched turnId on ingestSpokenStreamText (positional or conflicting opts) must be rejected without touching spoken state
    assert.equal(pipeline.ingestSpokenStreamText('Stale spoken A', 'turn-A', { version: vB }), false);
    assert.equal(pipeline.ingestSpokenStreamText('Conflicting spoken', 'turn-B', { version: vB, turn_id: 'turn-A' }), false);
    assert.equal(h.window._assistantTurnSpokenSplit, false);

    // Mismatched turnId on sealTurnEnd must NOT mark B as sent or seal B
    assert.equal(pipeline.sealTurnEnd('turn-A'), false);
    assert.equal(h.window._assistantTurnEndSealed, false);
    assert.equal(h.messages[0].status, 'streaming');

    // Matching turnId seals B cleanly
    assert.equal(pipeline.sealTurnEnd('turn-B'), true);
    assert.equal(h.window._assistantTurnEndSealed, true);
    assert.equal(h.messages[0].status, 'sent');

    // Omitted turnId still seals the current active turn
    pipeline.beginTurn({ turnId: 'turn-C' });
    assert.equal(pipeline.ingestTextChunk('Turn C text.', { isNewMessage: false }), true);
    assert.equal(pipeline.sealTurnEnd(), true);
    assert.equal(h.window._assistantTurnEndSealed, true);
    assert.equal(h.messages[1].status, 'sent');
});

test('legacy global shims are non-configurable so sloppy delete cannot detach currentTurnAssistantBubbles', () => {
    const h = createPipelineHarness({ mergeMessages: false });

    for (const prop of ALL_16_STREAMING_GLOBALS) {
        const desc = Object.getOwnPropertyDescriptor(h.window, prop);
        assert.ok(desc, `missing descriptor for ${prop}`);
        assert.equal(desc.configurable, false, `${prop} shim must be non-configurable to survive sloppy delete`);
    }

    // Reproduces tests/frontend/test_plugin_image_chat.py:174-189 (sloppy-mode delete in browser evaluate)
    const accepted = vm.runInContext(
        `(function () {
            window._nekoAssistantTurnId = 'plugin-passthrough-turn';
            delete window.currentTurnAssistantBubbles;
            return window.appendMessage('', 'assistant', true, {
                blocks: [{ type: 'image', url: 'data:image/png;base64,iVBORw0KGgo=' }]
            });
        })()`,
        h.context,
    );

    assert.equal(accepted, true);
    assert.equal(Array.isArray(h.window.currentTurnAssistantBubbles), true);
    assert.equal(h.window.currentTurnAssistantBubbles.length, 1);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].turnId, 'plugin-passthrough-turn');
    assert.equal(
        h.window.currentAssistantMessage && h.window.currentAssistantMessage.dataset.reactChatMessageId,
        h.messages[0].id,
    );
});

test('whenDrained during synchronous flushNow waits until batch completes or cancels on mid-batch reset', async () => {
    // 1) Subscriber calls whenDrained() on item 1, then calls reset() on item 1 -> MUST resolve cancelled
    const h1 = createPipelineHarness({ mergeMessages: false });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-flush-drain' });
    h1.window._assistantReplyQueue.push(
        { text: 'First sync item.', turnId: 'turn-flush-drain' },
        { text: 'Second sync item.', turnId: 'turn-flush-drain' },
    );
    let midBatchWaiter = null;
    let fired1 = false;
    p1.subscribe((snap, evt) => {
        if (!fired1 && evt.type === 'bubble-created') {
            fired1 = true;
            assert.equal(snap.phase, 'streaming', 'sync flush batch must remain in-flight during item 1');
            midBatchWaiter = p1.whenDrained('turn-flush-drain');
            p1.reset('character-switch');
        }
    });
    assert.equal(p1.flushNow(), false);
    assert.ok(midBatchWaiter);
    const resCancelled = await midBatchWaiter;
    assert.equal(resCancelled.drained, false, 'waiter registered mid-batch must cancel when reset() aborts flush');
    assert.equal(resCancelled.cancelled, true);

    // 2) Item 1 registers whenDrained(), item 2 calls reset() before batch exits -> MUST resolve cancelled
    // (Directly catches premature drain after item 1 callback returns, without relying on .then() microtask timing)
    const h2 = createPipelineHarness({ mergeMessages: false });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-flush-cancel-on-item2' });
    h2.window._assistantReplyQueue.push(
        { text: 'Batch item one.', turnId: 'turn-flush-cancel-on-item2' },
        { text: 'Batch item two.', turnId: 'turn-flush-cancel-on-item2' },
    );
    let waiterItem1 = null;
    let seenItem2 = 0;
    p2.subscribe((snap, evt) => {
        if (evt.type === 'bubble-created') {
            seenItem2 += 1;
            assert.equal(snap.phase, 'streaming', 'batch must stay streaming across both items');
            if (seenItem2 === 1) {
                waiterItem1 = p2.whenDrained('turn-flush-cancel-on-item2');
            } else if (seenItem2 === 2) {
                p2.reset('character-switch');
            }
        }
    });
    assert.equal(p2.flushNow(), false);
    assert.equal(seenItem2, 2);
    assert.ok(waiterItem1);
    const resCancelledOn2 = await waiterItem1;
    assert.equal(resCancelledOn2.drained, false, 'waiter from item 1 must not resolve drained before item 2 finishes');
    assert.equal(resCancelledOn2.cancelled, true);

    // 3) Control without reset(): waiter registered on item 1 resolves drained once batch completes
    const h3 = createPipelineHarness({ mergeMessages: false });
    const p3 = h3.window.AssistantTurnPipeline;
    p3.beginTurn({ turnId: 'turn-flush-ok' });
    h3.window._assistantReplyQueue.push(
        { text: 'Item one.', turnId: 'turn-flush-ok' },
        { text: 'Item two.', turnId: 'turn-flush-ok' },
    );
    let waiterOk = null;
    let countSeen = 0;
    p3.subscribe((_snap, evt) => {
        if (evt.type === 'bubble-created') {
            countSeen += 1;
            if (countSeen === 1) {
                waiterOk = p3.whenDrained('turn-flush-ok');
            }
        }
    });
    assert.equal(p3.flushNow(), true);
    assert.equal(countSeen, 2);
    const resOk = await waiterOk;
    assert.equal(resOk.drained, true);
    assert.equal(resOk.cancelled, false);
    assert.equal(h3.messages.length, 2);
});

test('outer segment/turn transitions abort if flush subscriber starts a new turn, and sealTurnEnd honors optional version', () => {
    // 1) Normal text startNewSegment aborts if flush subscriber calls beginTurn('turn-B')
    const h1 = createPipelineHarness({ mergeMessages: false });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-A' });
    h1.window._assistantReplyQueue.push(
        { text: 'A queued 1.', turnId: 'turn-A' },
        { text: 'A queued 2.', turnId: 'turn-A' },
    );
    let switched1 = false;
    p1.subscribe((_snap, evt) => {
        if (!switched1 && evt.type === 'bubble-created') {
            switched1 = true;
            p1.beginTurn({ turnId: 'turn-B', discardPending: true });
        }
    });
    assert.equal(h1.window.appendMessage('Stale A new segment', 'assistant', true), false);
    assert.equal(p1.getSnapshot().turnId, 'turn-B', 'outer text transition must not overwrite subscriber-started turn-B');
    assert.equal(h1.window._assistantTurnFullText, '', 'stale A text must not leak into turn-B');

    // 2) Spoken startNewSpokenSegment aborts if flush subscriber calls beginTurn('turn-B')
    const h2 = createPipelineHarness({ mergeMessages: false });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-A' });
    h2.window._assistantReplyQueue.push({ text: 'A spoken flush.', turnId: 'turn-A' });
    let switched2 = false;
    p2.subscribe((_snap, evt) => {
        if (!switched2 && evt.type === 'bubble-created') {
            switched2 = true;
            p2.beginTurn({ turnId: 'turn-B', discardPending: true });
        }
    });
    assert.equal(p2.ingestSpokenStreamText('Stale A spoken', 'turn-A', { isNewMessage: true }), false);
    assert.equal(p2.getSnapshot().turnId, 'turn-B');
    assert.equal(h2.window._assistantTurnSpokenText, '');

    // 3) Outer beginTurn() returns null without clobbering subscriber-started turn-B
    const h3 = createPipelineHarness({ mergeMessages: false });
    const p3 = h3.window.AssistantTurnPipeline;
    p3.beginTurn({ turnId: 'turn-A' });
    h3.window._assistantReplyQueue.push({ text: 'A begin flush.', turnId: 'turn-A' });
    let switched3 = false;
    p3.subscribe((_snap, evt) => {
        if (!switched3 && evt.type === 'bubble-created') {
            switched3 = true;
            p3.beginTurn({ turnId: 'turn-B', discardPending: true });
        }
    });
    assert.equal(p3.beginTurn({ turnId: 'turn-C' }), null, 'superseded beginTurn must return null');
    assert.equal(p3.getSnapshot().turnId, 'turn-B', 'subscriber-established turn-B must remain active');

    // 4) sealTurnEnd accepts optional version to reject stale instance of a reused turnId
    const h4 = createPipelineHarness({ mergeMessages: true });
    const p4 = h4.window.AssistantTurnPipeline;
    p4.beginTurn({ turnId: 'reused-id' });
    const v1 = p4.getSnapshot().version;
    p4.beginTurn({ turnId: 'reused-id', discardPending: true });
    const v2 = p4.getSnapshot().version;
    assert.notEqual(v1, v2);
    p4.ingestTextChunk('Instance 2 text.', { version: v2, isNewMessage: false });
    assert.equal(p4.sealTurnEnd('reused-id', { version: v1 }), false, 'stale version must not seal restarted turn with same ID');
    assert.equal(h4.window._assistantTurnEndSealed, false);
    assert.equal(p4.sealTurnEnd('reused-id', { version: v2 }), true, 'matching version seals restarted turn cleanly');
    assert.equal(h4.window._assistantTurnEndSealed, true);
});

test('host.appendMessage failures report false for createdVisibleBubble and flushNow without duplicating succeeded bubbles', () => {
    // 1) Realistic first sentence failing host.appendMessage must report createdVisibleBubble=false (preserving rollback draft)
    const h1 = createPipelineHarness({ mergeMessages: false, startNow: 500000 });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-host-fail' });
    const origAppend1 = h1.host.appendMessage;
    h1.host.appendMessage = () => {
        throw new Error('simulated host write failure');
    };
    const created = h1.window.appendMessage('Will fail to mount. ', 'assistant', true);
    assert.equal(created, false, 'failed host.appendMessage must not report createdVisibleBubble=true');
    assert.equal(h1.messages.length, 0);
    h1.host.appendMessage = origAppend1;

    // 2) flushNow returns false and skips flush event when any queued sentence fails host.appendMessage (without duplicating succeeded items)
    const h2 = createPipelineHarness({ mergeMessages: false });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-flush-fail' });
    h2.window._assistantReplyQueue.push(
        { text: 'Good first.', turnId: 'turn-flush-fail' },
        { text: 'Bad second.', turnId: 'turn-flush-fail' },
    );
    const origAppend2 = h2.host.appendMessage;
    let appendCalls = 0;
    h2.host.appendMessage = (msg) => {
        appendCalls += 1;
        if (appendCalls === 2) {
            throw new Error('simulated second bubble failure');
        }
        return origAppend2(msg);
    };
    const flushEvents = [];
    p2.subscribe((_snap, evt) => {
        if (evt.type === 'flush') flushEvents.push(evt);
    });
    assert.equal(p2.flushNow(), false, 'flushNow must return false when a queued sentence is dropped by host failure');
    assert.equal(flushEvents.length, 0, 'flushNow must not emit success flush event on dropped sentence');
    assert.equal(h2.messages.length, 1, 'first succeeded bubble stays once and is not duplicated');
});

test('legacy _assistantReplyVersion write mid-flush releases flush ownership and never wedges whenDrained or drops sentences', async () => {
    // 1) Direct flushNow() with subscriber bumping window._assistantReplyVersion on item 1
    const h1 = createPipelineHarness({ mergeMessages: false });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-ver-bump' });
    h1.window._assistantReplyQueue.push(
        { text: 'Ver item one.', turnId: 'turn-ver-bump' },
        { text: 'Ver item two.', turnId: 'turn-ver-bump' },
    );
    let bumped = false;
    let postBumpWaiter = null;
    p1.subscribe((_snap, evt) => {
        if (!bumped && evt.type === 'bubble-created') {
            bumped = true;
            h1.window._assistantReplyVersion = h1.window._assistantReplyVersion + 1;
            postBumpWaiter = p1.whenDrained('turn-ver-bump');
        }
    });
    assert.equal(p1.flushNow(), true, 'legacy version bump without reset/beginTurn must not abort flush');
    assert.equal(h1.messages.length, 2, 'second queued sentence must still be delivered');
    assert.ok(postBumpWaiter);
    const res1 = await postBumpWaiter;
    assert.equal(res1.drained, true, 'post-bump waiter must resolve drained after flush exits finally');
    assert.equal(res1.cancelled, false);
    const resAfter = await p1.whenDrained('turn-ver-bump');
    assert.equal(resAfter.drained, true, 'subsequent whenDrained must not wedge');
    assert.equal(p1.sealTurnEnd('turn-ver-bump'), true);
    assert.equal(p1.isInFlight(), false, 'sync flush token must be released so sealed turn is not stuck inFlight');

    // 2) appendMessage(..., true) flushing old queue with legacy version bump mid-flush does not drop new segment
    const h2 = createPipelineHarness({ mergeMessages: false, startNow: 600000 });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-seg-ver' });
    h2.window._assistantReplyQueue.push({ text: 'Old queued line.', turnId: 'turn-seg-ver' });
    let bumped2 = false;
    p2.subscribe((_snap, evt) => {
        if (!bumped2 && evt.type === 'bubble-created') {
            bumped2 = true;
            h2.window._assistantReplyVersion = h2.window._assistantReplyVersion + 1;
        }
    });
    const created = h2.window.appendMessage('Fresh segment sentence. ', 'assistant', true);
    assert.equal(created, true, 'new segment first chunk must not be silently dropped on legacy version write');
    assert.equal(h2.messages.length, 2);
    assert.equal(h2.messages[1].blocks[0].text, 'Fresh segment sentence.');
    const res2 = await p2.whenDrained('turn-seg-ver');
    assert.equal(res2.drained, true);
});

test('nested re-entrant flushNow keeps outer batch in-flight and never fires premature drain or idle', async () => {
    // 1) Nested flushNow() followed by reset() before outer item 2 -> outer waiter MUST cancel
    const h1 = createPipelineHarness({ mergeMessages: false });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-nested-cancel' });
    h1.window._assistantReplyQueue.push(
        { text: 'Outer 1.', turnId: 'turn-nested-cancel' },
        { text: 'Outer 2.', turnId: 'turn-nested-cancel' },
    );
    let outerWaiter = null;
    let entered = false;
    let idleCountRightAfterInner = -1;
    p1.subscribe((_snap, evt) => {
        if (!entered && evt.type === 'bubble-created') {
            entered = true;
            outerWaiter = p1.whenDrained('turn-nested-cancel');
            h1.window._assistantReplyQueue.push({ text: 'Inner 1.', turnId: 'turn-nested-cancel' });
            assert.equal(p1.flushNow(), true, 'nested flushNow succeeds for its own inner item');
            idleCountRightAfterInner = h1.idleEvents.length;
            p1.reset('character-switch');
        }
    });
    assert.equal(p1.flushNow(), false, 'outer flushNow aborts after subscriber reset()');
    assert.equal(idleCountRightAfterInner, 0, 'inner flushNow must not emit neko-realistic-queue-idle while outer batch is active');
    assert.equal(h1.idleEvents.length, 0);
    assert.equal(h1.messages.length, 2, 'Outer 2 must not be emitted after reset()');
    const resCancelled = await outerWaiter;
    assert.equal(resCancelled.drained, false, 'inner flushNow must not prematurely resolve outer whenDrained waiter');
    assert.equal(resCancelled.cancelled, true);

    // 2) Nested flushNow() without reset() -> emits idle ONCE after all 3 items complete, then resolves drained
    const h2 = createPipelineHarness({ mergeMessages: false });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-nested-ok' });
    h2.window._assistantReplyQueue.push(
        { text: 'Outer A.', turnId: 'turn-nested-ok' },
        { text: 'Outer B.', turnId: 'turn-nested-ok' },
    );
    let waiterOk = null;
    let entered2 = false;
    let idleAfterInner2 = -1;
    p2.subscribe((_snap, evt) => {
        if (!entered2 && evt.type === 'bubble-created') {
            entered2 = true;
            waiterOk = p2.whenDrained('turn-nested-ok');
            h2.window._assistantReplyQueue.push({ text: 'Inner A.', turnId: 'turn-nested-ok' });
            assert.equal(p2.flushNow(), true);
            idleAfterInner2 = h2.idleEvents.length;
        }
    });
    assert.equal(p2.flushNow(), true);
    assert.equal(idleAfterInner2, 0, 'inner flushNow must not dispatch idle before outer item B');
    assert.equal(h2.idleEvents.length, 1, 'idle fires exactly once after outer batch completes');
    assert.deepEqual(
        h2.messages.map((m) => m.blocks[0].text),
        ['Outer A.', 'Inner A.', 'Outer B.'],
    );
    const resOk = await waiterOk;
    assert.equal(resOk.drained, true);
    assert.equal(resOk.cancelled, false);
});

test('neko-realistic-queue-idle listener preemption aborts outer beginTurn, text/spoken new-segment, and flushNow', () => {
    // 1) Outer beginTurn('turn-C') aborted if idle listener starts 'turn-B'
    const h1 = createPipelineHarness({ mergeMessages: false });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-A' });
    h1.window._assistantReplyQueue.push({ text: 'A tail.', turnId: 'turn-A' });
    let fired1 = false;
    h1.window.addEventListener('neko-realistic-queue-idle', () => {
        if (fired1) return;
        fired1 = true;
        p1.beginTurn({ turnId: 'turn-B', discardPending: true });
    });
    assert.equal(p1.beginTurn({ turnId: 'turn-C' }), null, 'outer beginTurn must abort when idle listener started turn-B');
    assert.equal(p1.getSnapshot().turnId, 'turn-B');

    // 2) Outer appendMessage(..., true) aborted if idle listener starts 'turn-B'
    const h2 = createPipelineHarness({ mergeMessages: false });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-A' });
    h2.window._assistantReplyQueue.push({ text: 'A tail.', turnId: 'turn-A' });
    let fired2 = false;
    h2.window.addEventListener('neko-realistic-queue-idle', () => {
        if (fired2) return;
        fired2 = true;
        p2.beginTurn({ turnId: 'turn-B', discardPending: true });
    });
    assert.equal(h2.window.appendMessage('Stale outer text. ', 'assistant', true), false);
    assert.equal(p2.getSnapshot().turnId, 'turn-B');
    assert.equal(h2.window._assistantTurnFullText, '');

    // 3) Outer ingestSpokenStreamText(..., { isNewMessage: true }) aborted if idle listener starts 'turn-B'
    const h3 = createPipelineHarness({ mergeMessages: false });
    const p3 = h3.window.AssistantTurnPipeline;
    p3.beginTurn({ turnId: 'turn-A' });
    h3.window._assistantReplyQueue.push({ text: 'A tail.', turnId: 'turn-A' });
    let fired3 = false;
    h3.window.addEventListener('neko-realistic-queue-idle', () => {
        if (fired3) return;
        fired3 = true;
        p3.beginTurn({ turnId: 'turn-B', discardPending: true });
    });
    assert.equal(p3.ingestSpokenStreamText('Stale spoken', 'turn-A', { isNewMessage: true }), false);
    assert.equal(p3.getSnapshot().turnId, 'turn-B');
    assert.equal(h3.window._assistantTurnSpokenText, '');

    // 4) Outer flushNow() returns false and skips stale flush event if idle listener starts 'turn-B'
    const h4 = createPipelineHarness({ mergeMessages: false });
    const p4 = h4.window.AssistantTurnPipeline;
    p4.beginTurn({ turnId: 'turn-A' });
    h4.window._assistantReplyQueue.push({ text: 'A tail.', turnId: 'turn-A' });
    let fired4 = false;
    const flushEvents = [];
    p4.subscribe((_snap, evt) => {
        if (evt.type === 'flush') flushEvents.push(evt);
    });
    h4.window.addEventListener('neko-realistic-queue-idle', () => {
        if (fired4) return;
        fired4 = true;
        p4.beginTurn({ turnId: 'turn-B', discardPending: true });
    });
    assert.equal(p4.flushNow(), false);
    assert.equal(flushEvents.length, 0);
    assert.equal(p4.getSnapshot().turnId, 'turn-B');
});

test('delivery_ids remain staged and are not transferred when sync flush is preempted on text or spoken transitions', () => {
    const sampleOutcomeBlock = (commId) => ({
        type: 'task_outcome',
        commissionId: commId,
        status: 'completed',
        title: 'Report ready',
        detailRef: { page: 'commission', commission: commId },
    });

    // 1) Normal text branch preempted via bubble-created subscriber starting turn-B
    const h1 = createPipelineHarness({ mergeMessages: false, startNow: 700000 });
    const p1 = h1.window.AssistantTurnPipeline;
    assert.equal(
        h1.window.stageReactTaskOutcome({ delivery_id: 'deliv-text-1', block: sampleOutcomeBlock('comm-1') }),
        true,
    );
    p1.beginTurn({ turnId: 'turn-A' });
    h1.window._assistantReplyQueue.push({ text: 'A old queued.', turnId: 'turn-A' });
    let preempted1 = false;
    p1.subscribe((_snap, evt) => {
        if (!preempted1 && evt.type === 'bubble-created') {
            preempted1 = true;
            p1.beginTurn({ turnId: 'turn-B', discardPending: true });
            h1.window.appendMessage('Subscriber turn-B bubble. ', 'assistant', true, { turn_id: 'turn-B' });
        }
    });
    assert.equal(
        h1.window.appendMessage('Aborted outer for B. ', 'assistant', true, {
            turn_id: 'turn-B',
            delivery_ids: ['deliv-text-1'],
        }),
        false,
    );
    const turnBBubbles = h1.messages.filter((m) => m.turnId === 'turn-B');
    assert.equal(turnBBubbles.length, 1);
    assert.equal(
        turnBBubbles[0].blocks.some((b) => b.type === 'task_outcome'),
        false,
        'preempted outer delivery_ids must NOT be stolen by subscriber-created turn-B bubble',
    );
    // Staged outcome must remain intact for a subsequent non-preempted turn
    p1.beginTurn({ turnId: 'turn-C', discardPending: true });
    assert.equal(
        h1.window.appendMessage('Legitimate turn-C bubble. ', 'assistant', true, {
            turn_id: 'turn-C',
            delivery_ids: ['deliv-text-1'],
        }),
        true,
    );
    const turnCBubbles = h1.messages.filter((m) => m.turnId === 'turn-C');
    assert.equal(turnCBubbles.length, 1);
    assert.equal(
        turnCBubbles[0].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'comm-1'),
        true,
        'staged delivery_id must still attach when later delivered without preemption',
    );

    // 2) Spoken branch preempted via neko-realistic-queue-idle listener starting turn-B
    const h2 = createPipelineHarness({ mergeMessages: false, startNow: 710000 });
    const p2 = h2.window.AssistantTurnPipeline;
    assert.equal(
        h2.window.stageReactTaskOutcome({ delivery_id: 'deliv-spoken-1', block: sampleOutcomeBlock('comm-2') }),
        true,
    );
    p2.beginTurn({ turnId: 'turn-A' });
    h2.window._assistantReplyQueue.push({ text: 'A spoken queued.', turnId: 'turn-A' });
    let preempted2 = false;
    h2.window.addEventListener('neko-realistic-queue-idle', () => {
        if (preempted2) return;
        preempted2 = true;
        p2.beginTurn({ turnId: 'turn-B', discardPending: true });
        h2.window.appendMessage('Subscriber turn-B spoken-preempt bubble. ', 'assistant', true, { turn_id: 'turn-B' });
    });
    assert.equal(
        h2.window.appendMessage('Aborted spoken.', 'assistant', true, {
            ui_enabled: false,
            tts_enabled: true,
            turn_id: 'turn-B',
            delivery_ids: ['deliv-spoken-1'],
        }),
        false,
    );
    const turnB2 = h2.messages.filter((m) => m.turnId === 'turn-B');
    assert.equal(turnB2.length, 1);
    assert.equal(
        turnB2[0].blocks.some((b) => b.type === 'task_outcome'),
        false,
        'preempted spoken delivery_ids must not leak to subscriber turn-B',
    );
    p2.beginTurn({ turnId: 'turn-C', discardPending: true });
    assert.equal(
        h2.window.appendMessage('Legitimate turn-C after spoken preempt. ', 'assistant', true, {
            turn_id: 'turn-C',
            delivery_ids: ['deliv-spoken-1'],
        }),
        true,
    );
    const turnC2 = h2.messages.filter((m) => m.turnId === 'turn-C');
    assert.equal(
        turnC2[0].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'comm-2'),
        true,
    );
});

test('flushNow reports failure when pending-host 50-item cap evicts a batch item, and succeeds when all retained or delivered mid-batch', () => {
    // 1) 51 queued items while host is unmounted -> item 1 evicted by cap 50 -> flushNow() === false & no flush event
    const h1 = createPipelineHarness({ mergeMessages: false, hostReady: false });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-cap-evict' });
    for (let i = 1; i <= 51; i++) {
        h1.window._assistantReplyQueue.push({ text: `Pending sentence ${i}.`, turnId: 'turn-cap-evict' });
    }
    const flushEvents1 = [];
    p1.subscribe((_snap, evt) => {
        if (evt.type === 'flush') flushEvents1.push(evt);
    });
    assert.equal(p1.flushNow(), false, 'flushNow must return false when 50-item pending cap evicts item 1');
    assert.equal(flushEvents1.length, 0, 'flushNow must not emit success flush event when a batch item was evicted');
    // Mount host later and trigger replay via a new bubble -> 50 surviving items (2..51) + trigger bubble delivered once each
    h1.window.reactChatWindowHost = h1.host;
    h1.window._assistantReplyQueue.push({ text: 'Replay trigger.', turnId: 'turn-cap-evict' });
    assert.equal(p1.flushNow(), true);
    assert.equal(h1.messages.length, 51, '50 surviving queued messages + 1 trigger message, zero duplicates');
    assert.equal(h1.messages[0].blocks[0].text, 'Pending sentence 2.');
    assert.equal(h1.messages[49].blocks[0].text, 'Pending sentence 51.');
    assert.equal(h1.messages[50].blocks[0].text, 'Replay trigger.');

    // 2) Exactly 50 queued items while host is unmounted -> zero eviction -> flushNow() === true & emits flush
    const h2 = createPipelineHarness({ mergeMessages: false, hostReady: false });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-cap-exact' });
    for (let i = 1; i <= 50; i++) {
        h2.window._assistantReplyQueue.push({ text: `Exact cap ${i}.`, turnId: 'turn-cap-exact' });
    }
    const flushEvents2 = [];
    p2.subscribe((_snap, evt) => {
        if (evt.type === 'flush') flushEvents2.push(evt);
    });
    assert.equal(p2.flushNow(), true, '50 retained pending messages must succeed');
    assert.equal(flushEvents2.length, 1);

    // 3) Host mounts mid-batch: item 1 moves from pending queue to host during item 2 -> still allRetained=true, zero duplicates
    //    Verified both with standard Set/WeakSet AND with WeakSet/Set unavailable (compat fallback)
    for (const compatOpts of [
        {},
        { disableWeakSet: true, disableSet: true },
    ]) {
        const h3 = createPipelineHarness(Object.assign({ mergeMessages: false, hostReady: false }, compatOpts));
        const p3 = h3.window.AssistantTurnPipeline;
        p3.beginTurn({ turnId: 'turn-mid-mount' });
        h3.window._assistantReplyQueue.push(
            { text: 'Pre-mount item 1.', turnId: 'turn-mid-mount' },
            { text: 'Post-mount item 2.', turnId: 'turn-mid-mount' },
        );
        let mounted = false;
        const flushEvents3 = [];
        p3.subscribe((_snap, evt) => {
            if (evt.type === 'flush') flushEvents3.push(evt);
            if (!mounted && evt.type === 'bubble-created') {
                mounted = true;
                h3.window.reactChatWindowHost = h3.host;
            }
        });
        assert.equal(p3.flushNow(), true, 'item 1 delivered to newly mounted host must count as retained, not evicted');
        assert.equal(flushEvents3.length, 1);
        assert.deepEqual(
            h3.messages.map((m) => m.blocks[0].text),
            ['Pre-mount item 1.', 'Post-mount item 2.'],
        );
    }
});

test('sealTurnEnd patches pending-host message when mounted host.updateMessage returns null before replay', () => {
    // 1) Message queued while host is unmounted; host mounts before replay; sealTurnEnd() runs ->
    //    host.updateMessage() returns null -> setReactMessageStatus MUST fall back to _patchPendingHostMessage
    const h1 = createPipelineHarness({ mergeMessages: false, hostReady: false });
    const p1 = h1.window.AssistantTurnPipeline;
    p1.beginTurn({ turnId: 'turn-seal-before-replay' });
    h1.window._assistantReplyQueue.push({ text: 'Queued before host mount.', turnId: 'turn-seal-before-replay' });
    assert.equal(p1.flushNow(), true);
    assert.equal(h1.messages.length, 0, 'message must still sit in pending queue while host is unmounted');

    // Mount host without replaying pending queue yet (host.updateMessage returns null for unknown ID, matching real host)
    let updateCalls = 0;
    const origUpdate1 = h1.host.updateMessage;
    h1.host.updateMessage = (id, patch) => {
        updateCalls += 1;
        return origUpdate1(id, patch);
    };
    h1.window.reactChatWindowHost = h1.host;
    assert.equal(p1.sealTurnEnd('turn-seal-before-replay'), true);
    assert.equal(updateCalls, 1, 'setReactMessageStatus must still attempt host.updateMessage first');

    // Now trigger pending queue replay via a subsequent bubble
    p1.beginTurn({ turnId: 'turn-replay-trigger', discardPending: true });
    h1.window._assistantReplyQueue.push({ text: 'Replay trigger.', turnId: 'turn-replay-trigger' });
    assert.equal(p1.flushNow(), true);
    const replayed = h1.messages.find((m) => m.turnId === 'turn-seal-before-replay');
    assert.ok(replayed, 'queued message must replay into host');
    assert.equal(replayed.status, 'sent', 'replayed message must arrive sealed (sent), not stuck in streaming');

    // 2) Compatibility: a test mock returning undefined (not null) must NOT rewrite _pendingHostMessages
    const h2 = createPipelineHarness({ mergeMessages: false, hostReady: false });
    const p2 = h2.window.AssistantTurnPipeline;
    p2.beginTurn({ turnId: 'turn-undefined-mock' });
    h2.window._assistantReplyQueue.push({ text: 'Queued under undefined mock.', turnId: 'turn-undefined-mock' });
    assert.equal(p2.flushNow(), true);
    const mockCalls = [];
    h2.window.reactChatWindowHost = {
        appendMessage(msg) { return h2.host.appendMessage(msg); },
        updateMessage(id, patch) { mockCalls.push([id, patch]); return undefined; },
        getState() { return h2.host.getState(); },
        removeMessage(id) { return h2.host.removeMessage(id); },
    };
    assert.equal(p2.sealTurnEnd('turn-undefined-mock'), true);
    assert.equal(mockCalls.length, 1);
    assert.equal(mockCalls[0][1].status, 'sent');
    p2.beginTurn({ turnId: 'turn-undefined-replay', discardPending: true });
    h2.window._assistantReplyQueue.push({ text: 'Trigger replay.', turnId: 'turn-undefined-replay' });
    assert.equal(p2.flushNow(), true);
    const untouched = h2.messages.find((m) => m.turnId === 'turn-undefined-mock');
    assert.ok(untouched);
    assert.equal(untouched.status, 'streaming', 'strict === null guard must leave pending queue untouched for undefined-returning mocks');
});

test('#4958 #1: whenDrained supports AbortSignal and cancel() handle without leaking waiters or abort listeners', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;

    function createTrackedAbortController() {
        const ac = new AbortController();
        let activeAbortListeners = 0;
        const signal = {
            get aborted() {
                return ac.signal.aborted;
            },
            addEventListener(type, fn, opts) {
                if (type === 'abort') activeAbortListeners += 1;
                return ac.signal.addEventListener(type, fn, opts);
            },
            removeEventListener(type, fn, opts) {
                if (type === 'abort') activeAbortListeners = Math.max(0, activeAbortListeners - 1);
                return ac.signal.removeEventListener(type, fn, opts);
            },
        };
        return {
            abort: () => ac.abort(),
            signal,
            getActiveAbortListeners: () => activeAbortListeners,
        };
    }

    pipeline.beginTurn({ turnId: 'turn-abort-test' });
    h.window._assistantReplyQueue.push({ text: 'Still queued.', turnId: 'turn-abort-test' });
    assert.equal(pipeline.getPendingDrainWaiterCount(), 0);

    // 1) AbortSignal immediately removes waiter and abort listener, resolving cancelled
    const ac1 = createTrackedAbortController();
    const p1 = pipeline.whenDrained('turn-abort-test', { signal: ac1.signal });
    assert.equal(pipeline.getPendingDrainWaiterCount(), 1);
    assert.equal(ac1.getActiveAbortListeners(), 1);
    ac1.abort();
    assert.equal(pipeline.getPendingDrainWaiterCount(), 0, 'abort must unregister waiter synchronously');
    assert.equal(ac1.getActiveAbortListeners(), 0, 'abort must remove abort listener');
    assert.deepEqual({ ...(await p1) }, { drained: false, cancelled: true });

    // 2) Pre-aborted AbortSignal never registers a waiter or abort listener
    const preAborted = createTrackedAbortController();
    preAborted.abort();
    const pPre = pipeline.whenDrained('turn-abort-test', { signal: preAborted.signal });
    assert.equal(pipeline.getPendingDrainWaiterCount(), 0);
    assert.equal(preAborted.getActiveAbortListeners(), 0);
    assert.deepEqual({ ...(await pPre) }, { drained: false, cancelled: true });

    // 3) Explicit promise.cancel() immediately removes waiter AND detaches abort listener
    const ac2 = createTrackedAbortController();
    const p2 = pipeline.whenDrained('turn-abort-test', { signal: ac2.signal });
    assert.equal(typeof p2.cancel, 'function');
    assert.equal(pipeline.getPendingDrainWaiterCount(), 1);
    assert.equal(ac2.getActiveAbortListeners(), 1);
    assert.equal(p2.cancel(), true);
    assert.equal(pipeline.getPendingDrainWaiterCount(), 0, 'cancel() must unregister waiter synchronously');
    assert.equal(ac2.getActiveAbortListeners(), 0, 'cancel() must detach AbortSignal listener');
    assert.equal(p2.cancel(), false, 'second cancel() must be a no-op');
    assert.deepEqual({ ...(await p2) }, { drained: false, cancelled: true });

    // 4) Non-cancelled waiter drains normally AND detaches abort listener on settlement
    const ac3 = createTrackedAbortController();
    const p3 = pipeline.whenDrained('turn-abort-test', { signal: ac3.signal });
    assert.equal(pipeline.getPendingDrainWaiterCount(), 1);
    assert.equal(ac3.getActiveAbortListeners(), 1);
    pipeline.flushNow();
    assert.equal(pipeline.getPendingDrainWaiterCount(), 0);
    assert.equal(ac3.getActiveAbortListeners(), 0, 'normal drain must detach AbortSignal listener');
    assert.deepEqual({ ...(await p3) }, { drained: true, cancelled: false });
});

test('#4958 #3 (incl. #4917 B3): switch rollback restores pure-spoken turnId, spokenText, and compact caption', () => {
    const syncedCaptions = [];
    const h = createPipelineHarness({ mergeMessages: false });
    h.host.setCompactCaption = (caption) => {
        syncedCaptions.push(caption);
    };
    const pipeline = h.window.AssistantTurnPipeline;

    // Pure-spoken structured summary (ui_enabled=false, tts_enabled=true) with zero visible chat bubbles
    pipeline.beginTurn({ turnId: 'turn-pure-spoken-4917' });
    h.window.appendMessage('这是纯口播总结段。', 'assistant', true, {
        ui_enabled: false,
        tts_enabled: true,
        turn_id: 'turn-pure-spoken-4917',
    });
    assert.equal(h.messages.length, 0, 'pure-spoken chunk must not create chat bubble');
    assert.equal(pipeline.getSnapshot().turnId, 'turn-pure-spoken-4917');
    assert.equal(pipeline.getSnapshot().spokenText, '这是纯口播总结段。');
    assert.equal(pipeline.hasActiveTurnState(), true);

    const snapshot = pipeline.captureSwitchSnapshot();
    assert.equal(snapshot.turnId, 'turn-pure-spoken-4917');
    assert.equal(snapshot.spokenText, '这是纯口播总结段。');
    assert.equal(snapshot.spokenSplit, true);
    const originalSegmentId = snapshot.captionSegmentId;
    assert.ok(originalSegmentId, 'snapshot must preserve compact caption segmentId');

    // Simulate switch clearing chat state (before rollback)
    const captionsBeforeClear = h.captionEvents.length;
    h.window._resetReactChatSwitchState();
    assert.equal(pipeline.getSnapshot().turnId, null);
    assert.equal(pipeline.getSnapshot().spokenText, '');
    assert.equal(pipeline.hasActiveTurnState(), false);
    assert.equal(syncedCaptions[syncedCaptions.length - 1], null, 'switch reset must clear host store caption');

    // Rollback restores turnId, spokenText, spokenSplit, and re-emits compact caption to both store & event
    const restored = pipeline.restoreSwitchSnapshot(snapshot);
    assert.equal(restored, true);
    assert.equal(pipeline.getSnapshot().turnId, 'turn-pure-spoken-4917');
    assert.equal(pipeline.getSnapshot().spokenText, '这是纯口播总结段。');
    assert.equal(pipeline.getSnapshot().spokenSplit, true);
    assert.equal(pipeline.hasActiveTurnState(), true);
    assert.ok(h.captionEvents.length > captionsBeforeClear, 'rollback must re-emit compact caption event');
    const lastCaptionEvent = h.captionEvents[h.captionEvents.length - 1];
    assert.equal(lastCaptionEvent.turnId, 'turn-pure-spoken-4917');
    assert.equal(lastCaptionEvent.segmentId, originalSegmentId);
    assert.equal(lastCaptionEvent.text, '这是纯口播总结段。');
    const restoredHostCaption = syncedCaptions[syncedCaptions.length - 1];
    assert.equal(restoredHostCaption.turnId, 'turn-pure-spoken-4917');
    assert.equal(restoredHostCaption.segmentId, originalSegmentId);
    assert.equal(restoredHostCaption.text, '这是纯口播总结段。');
    assert.equal(restoredHostCaption.isEnded, false);
    assert.equal(restoredHostCaption.isTurnEnded, false);
    assert.deepEqual(
        Array.from(restoredHostCaption.segments, (s) => ({ segmentId: s.segmentId, text: s.text })),
        [{ segmentId: originalSegmentId, text: '这是纯口播总结段。' }],
    );
});

test('Greptile P2 #1: switch rollback restores multi-segment captions (A + B) and host end flags', () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    let hostCaption = null;
    h.host.setCompactCaption = (cap) => {
        if (!cap) {
            hostCaption = null;
            return null;
        }
        if (Array.isArray(cap.segments) && cap.segments.length > 0) {
            hostCaption = {
                turnId: cap.turnId,
                segmentId: cap.segmentId,
                text: cap.text,
                lastSegmentText: cap.lastSegmentText,
                isEnded: cap.isEnded === true,
                isTurnEnded: cap.isTurnEnded === true,
                segments: Array.from(cap.segments, (s) => ({ segmentId: s.segmentId, text: s.text })),
            };
            return hostCaption;
        }
        const prevSegs = (hostCaption && hostCaption.turnId === cap.turnId && Array.isArray(hostCaption.segments))
            ? hostCaption.segments.slice()
            : [];
        const segId = cap.segmentId || `seg-${prevSegs.length}`;
        const idx = prevSegs.findIndex((s) => s.segmentId === segId);
        if (idx >= 0) prevSegs[idx] = { segmentId: segId, text: cap.text };
        else prevSegs.push({ segmentId: segId, text: cap.text });
        hostCaption = {
            turnId: cap.turnId,
            segmentId: segId,
            text: prevSegs.map((s) => s.text).join(' '),
            lastSegmentText: cap.text,
            isEnded: cap.isEnded === true,
            isTurnEnded: cap.isTurnEnded === true,
            segments: prevSegs,
        };
        return hostCaption;
    };
    h.host.getCompactCaption = () => (
        hostCaption
            ? {
                ...hostCaption,
                segments: hostCaption.segments.map((s) => ({ segmentId: s.segmentId, text: s.text })),
            }
            : null
    );

    // Segment A (pure-spoken summary) followed by Segment B (new spoken segment on same turnId)
    pipeline.beginTurn({ turnId: 'turn-multi-seg-rollback' });
    h.window.appendMessage('第一段纯口播。', 'assistant', true, {
        turn_id: 'turn-multi-seg-rollback',
        ui_enabled: false,
        tts_enabled: true,
    });
    const segAId = h.window._nekoCompactCaptionSegmentId;
    h.window.appendMessage('第二段接着说。', 'assistant', true, {
        turn_id: 'turn-multi-seg-rollback',
        ui_enabled: false,
        tts_enabled: true,
    });
    const segBId = h.window._nekoCompactCaptionSegmentId;
    assert.notEqual(segAId, segBId);
    // Simulate host having recorded turn-ending (isEnded=true, isTurnEnded=false) before switch starts
    hostCaption.isEnded = true;
    hostCaption.isTurnEnded = false;

    const snapshot = pipeline.captureSwitchSnapshot();
    const eventsBeforeSwitch = h.captionEvents.length;

    // Switch starts -> clears pipeline + host caption
    pipeline.reset('character-switch');
    assert.equal(hostCaption, null);

    // Switch fails -> rollback must restore BOTH segments A & B plus exact isEnded/isTurnEnded flags
    const restored = pipeline.restoreSwitchSnapshot(snapshot);
    assert.equal(restored, true);
    assert.ok(hostCaption, 'host caption must be restored');
    assert.equal(hostCaption.turnId, 'turn-multi-seg-rollback');
    assert.equal(hostCaption.text, '第一段纯口播。 第二段接着说。');
    assert.equal(hostCaption.isEnded, true);
    assert.equal(hostCaption.isTurnEnded, false);
    assert.deepEqual(hostCaption.segments, [
        { segmentId: segAId, text: '第一段纯口播。' },
        { segmentId: segBId, text: '第二段接着说。' },
    ]);

    // Legacy window fallback also receives both segments in order (marked as __replay),
    // with exact isEnded / isTurnEnded flags attached on the final replayed segment.
    const replayedEvents = h.captionEvents.slice(eventsBeforeSwitch);
    assert.equal(replayedEvents.length, 2);
    assert.equal(replayedEvents[0].segmentId, segAId);
    assert.equal(replayedEvents[0].text, '第一段纯口播。');
    assert.equal(replayedEvents[0].__replay, true);
    assert.equal(replayedEvents[0].isEnded, undefined);
    assert.equal(replayedEvents[0].isTurnEnded, undefined);
    assert.equal(replayedEvents[1].segmentId, segBId);
    assert.equal(replayedEvents[1].text, '第二段接着说。');
    assert.equal(replayedEvents[1].__replay, true);
    assert.equal(replayedEvents[1].isEnded, true);
    assert.equal(replayedEvents[1].isTurnEnded, false);
});

test('cloud-pr-review: flushAndSealTurnEnd and stopOutputOnSessionEnd stay resilient when host.updateMessage throws', async () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    pipeline.beginTurn({ turnId: 'turn-throw-seal' });
    h.window.appendMessage('气泡一', 'assistant', true, { turn_id: 'turn-throw-seal' });
    h.host.updateMessage = () => {
        throw new Error('simulated host failure');
    };
    assert.doesNotThrow(() => pipeline.flushAndSealTurnEnd('turn-throw-seal'));
    assert.equal(pipeline.getSnapshot().endSealed, true);

    pipeline.beginTurn({ turnId: 'turn-throw-end' });
    h.host.updateMessage = () => {};
    h.window.appendMessage('气泡二', 'assistant', true, { turn_id: 'turn-throw-end' });
    h.window._assistantReplyQueue.push({ text: '仍在队列中。', turnId: 'turn-throw-end' });
    const drainPromise = pipeline.whenDrained('turn-throw-end');
    assert.equal(pipeline.getPendingDrainWaiterCount(), 1);
    h.host.updateMessage = () => {
        throw new Error('simulated host failure on session end');
    };
    assert.doesNotThrow(() => pipeline.stopOutputOnSessionEnd('test'));
    assert.equal(pipeline.getActiveBubble(), null);
    assert.equal(pipeline.getTurnBubbles().length, 0);
    assert.equal(pipeline.getPendingDrainWaiterCount(), 0);
    const drainRes = await drainPromise;
    assert.equal(drainRes.cancelled, true);
});

test('cloud-pr-review: fallback caption segment recording updates in-place when segmentId is empty', () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    // Remove host.getCompactCaption so captureSwitchSnapshot uses internal _state.captionSegments fallback
    delete h.host.getCompactCaption;
    pipeline.beginTurn({ turnId: 'turn-empty-seg' });
    h.window._nekoCompactCaptionSegmentId = '';
    h.window.appendMessage('你好', 'assistant', false, { turn_id: 'turn-empty-seg', ui_enabled: false, tts_enabled: true });
    h.window.appendMessage('呀', 'assistant', false, { turn_id: 'turn-empty-seg', ui_enabled: false, tts_enabled: true });
    h.window.appendMessage('，今天', 'assistant', false, { turn_id: 'turn-empty-seg', ui_enabled: false, tts_enabled: true });
    const snap = pipeline.captureSwitchSnapshot();
    assert.ok(snap.compactCaption, 'fallback compactCaption should be captured');
    assert.equal(snap.compactCaption.segments.length, 1);
    assert.equal(snap.compactCaption.text, '你好呀，今天');
});

test('app-buttons waitForAssistantTurnEnd uses AssistantTurnPipeline without setInterval and honors real response_discarded branch', async () => {
    const fnStart = APP_BUTTONS_SOURCE.indexOf('    function isAssistantTextResponseInFlight(');
    const fnEnd = APP_BUTTONS_SOURCE.indexOf('    // ======================== init', fnStart);
    assert.ok(fnStart >= 0 && fnEnd > fnStart, 'failed to slice app-buttons inflight/wait helpers');
    const buttonsCoreSlice = APP_BUTTONS_SOURCE.slice(fnStart, fnEnd);

    const clearPendingStart = APP_WEBSOCKET_SOURCE.indexOf('    function clearPendingAssistantTurnStart() {');
    const clearPendingEnd = APP_WEBSOCKET_SOURCE.indexOf('    function clearPendingRollbackForRequest(', clearPendingStart);
    assert.ok(clearPendingStart >= 0 && clearPendingEnd > clearPendingStart, 'failed to slice clearPendingAssistantTurnStart');
    const clearPendingSlice = APP_WEBSOCKET_SOURCE.slice(clearPendingStart, clearPendingEnd);

    const discardAnchor = "response_discarded(response, _thisSocket) {";
    const discardStart = APP_WEBSOCKET_SOURCE.indexOf(discardAnchor);
    const discardBodyStart = discardStart + discardAnchor.length;
    const discardEnd = APP_WEBSOCKET_SOURCE.indexOf('var _isResponseTooLong = false;', discardBodyStart);
    assert.ok(discardStart >= 0 && discardEnd > discardBodyStart, 'failed to slice real response_discarded branch');
    const responseDiscardedBody = APP_WEBSOCKET_SOURCE.slice(discardBodyStart, discardEnd);

    const h = createPipelineHarness({ mergeMessages: false, startNow: 200000 });
    const pipeline = h.window.AssistantTurnPipeline;
    let setIntervalCalls = 0;
    const S = {
        assistantTurnId: 'turn-btn-1',
        assistantTurnCompletedId: null,
        assistantTurnSettledId: null,
        assistantPendingTurnServerId: 'srv-1',
        assistantTurnAwaitingBubble: true,
        assistantTurnRequestId: 'req-retry-1',
        pendingTextTurnSubmitAt: 195000,
        suppressAssistantStreamUntilNextSession: false,
        incomingAudioEpoch: 0,
        incomingAudioBlobQueue: [],
        pendingAudioChunkMetaQueue: [],
    };
    h.window.invalidatePendingMusicSearch = () => {};
    h.window.clearAudioQueue = async () => {};

    const runner = vm.runInNewContext(
        `(function() {
            var mod = {};
            function notifyStickerTurnState() {
                window.dispatchEvent(new CustomEvent('neko-sticker-turn-state'));
            }
            function emitAssistantSpeechCancel(reason) {
                window.dispatchEvent(new CustomEvent('neko-assistant-speech-cancel', { detail: { reason: reason } }));
            }
            function clearPendingUserActivityCancel() {}
            function logAssistantLifecycle() {}
            function resolveAssistantRequestId(reqId) { return reqId || ''; }
            function clearPendingPartialPolicyStatus() {}
            ${buttonsCoreSlice}
            ${clearPendingSlice}
            function handleResponseDiscarded(response) {
                var _thisSocket = S.socket || null;
                ${responseDiscardedBody}
            }
            return {
                waitForAssistantTurnEnd: waitForAssistantTurnEnd,
                isAssistantTextResponseInFlight: isAssistantTextResponseInFlight,
                handleResponseDiscarded: handleResponseDiscarded,
                clearPendingAssistantTurnStart: clearPendingAssistantTurnStart,
            };
        })()`,
        {
            window: h.window,
            S,
            CustomEvent: h.context.CustomEvent,
            Date: h.context.Date,
            console: h.context.console,
            setTimeout: h.context.setTimeout,
            clearTimeout: h.context.clearTimeout,
            setInterval: () => { setIntervalCalls += 1; return 1; },
            clearInterval() {},
        },
    );

    // 1) Real response_discarded(will_retry=true) refreshes pendingTextTurnSubmitAt and keeps wait pending
    pipeline.beginTurn({ turnId: 'turn-btn-1' });
    let resolved1 = false;
    const p1 = runner.waitForAssistantTurnEnd(10000).then((r) => { resolved1 = r; });
    await h.flushMicrotasks();
    assert.equal(resolved1, false);
    assert.equal(setIntervalCalls, 0);

    await h.advanceTime(4000);
    const nowAtRetry = h.context.Date.now();
    assert.equal(nowAtRetry, 204000);
    runner.handleResponseDiscarded({
        type: 'response_discarded',
        reason: 'retry_after_filter',
        will_retry: true,
        request_id: 'req-retry-1',
        attempt: 1,
        max_attempts: 2,
    });
    await h.flushMicrotasks();
    assert.equal(S.assistantTurnId, null, 'response_discarded must clear current assistantTurnId');
    assert.equal(
        S.pendingTextTurnSubmitAt,
        nowAtRetry,
        'real response_discarded(will_retry=true) must refresh pendingTextTurnSubmitAt to current clock',
    );
    assert.equal(runner.isAssistantTextResponseInFlight(), true);
    assert.equal(resolved1, false, 'wait must stay pending while will_retry keeps pendingTextTurnSubmitAt fresh');

    // Retried turn finishes cleanly -> resolves without polling
    runner.clearPendingAssistantTurnStart();
    await h.flushMicrotasks();
    await p1;
    assert.equal(resolved1, 'not_in_flight_event');
    assert.equal(setIntervalCalls, 0, 'waitForAssistantTurnEnd must never invoke setInterval');

    // 2) Real response_discarded(will_retry=false) clears pendingTextTurnSubmitAt and settles via status event
    S.assistantTurnId = 'turn-btn-2';
    S.assistantTurnCompletedId = null;
    S.assistantTurnAwaitingBubble = true;
    S.pendingTextTurnSubmitAt = h.context.Date.now();
    pipeline.beginTurn({ turnId: 'turn-btn-2' });
    let resolved2 = false;
    const p2 = runner.waitForAssistantTurnEnd(10000).then((r) => { resolved2 = r; });
    await h.flushMicrotasks();
    assert.equal(resolved2, false);

    runner.handleResponseDiscarded({
        type: 'response_discarded',
        reason: 'cancelled_no_retry',
        will_retry: false,
        request_id: 'req-no-retry-2',
    });
    await h.flushMicrotasks();
    await p2;
    assert.equal(S.pendingTextTurnSubmitAt, 0, 'non-retry response_discarded must clear pendingTextTurnSubmitAt');
    assert.equal(resolved2, 'not_in_flight_event', 'non-retry response_discarded must resolve wait via status notification');
    assert.equal(setIntervalCalls, 0, 'waitForAssistantTurnEnd must never invoke setInterval');
});

test('zero-polling waitForAssistantTurnEnd resolves immediately on all 4 in-flight clearing paths (never hangs 15s)', async () => {
    // Load real app-buttons.js and app-websocket.js helpers into a deterministic fake-clock VM
    let nowMs = 100000;
    let nextTimerId = 1;
    const timers = new Map();
    const listeners = new Map();
    const dispatchedEvents = [];

    function fakeSetTimeout(fn, delay) {
        const id = nextTimerId++;
        timers.set(id, { id, fn, dueAt: nowMs + Math.max(0, Number(delay) || 0) });
        return id;
    }
    function fakeClearTimeout(id) {
        timers.delete(id);
    }
    function advanceTime(ms) {
        const target = nowMs + ms;
        while (true) {
            let earliest = null;
            for (const entry of timers.values()) {
                if (entry.dueAt <= target && (!earliest || entry.dueAt < earliest.dueAt)) {
                    earliest = entry;
                }
            }
            if (!earliest) break;
            timers.delete(earliest.id);
            nowMs = earliest.dueAt;
            earliest.fn();
        }
        nowMs = target;
    }
    class FakeCustomEvent {
        constructor(type, init = {}) {
            this.type = type;
            this.detail = init.detail;
        }
    }
    class FakeDate extends Date {
        constructor(...args) { super(...(args.length ? args : [nowMs])); }
        static now() { return nowMs; }
    }

    const S = {
        assistantTurnId: null,
        assistantTurnCompletedId: null,
        assistantPendingTurnServerId: null,
        assistantTurnAwaitingBubble: false,
        pendingTextTurnSubmitAt: 0,
        isTextSessionActive: false,
        isRecording: false,
        socket: null,
        suppressAssistantStreamUntilNextSession: false,
        incomingAudioEpoch: 0,
        incomingAudioBlobQueue: [],
        pendingAudioChunkMetaQueue: [],
    };
    const windowObj = {
        appState: S,
        lanlan_config: { lanlan_name: 'Neko' },
        _lastSubmittedText: '',
        _lastSubmittedRequestId: '',
        CustomEvent: FakeCustomEvent,
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            const set = listeners.get(type);
            if (set) set.delete(fn);
        },
        dispatchEvent(evt) {
            dispatchedEvents.push(evt.type);
            const set = listeners.get(evt.type);
            if (set) {
                for (const fn of Array.from(set)) fn(evt);
            }
            return true;
        },
        reactChatWindowHost: {
            clearPendingRollbackDraft() {},
            updateMessage() {},
            removeMessage() {},
            appendMessage() { return 'msg-status-1'; },
            getState() { return { messages: [] }; },
        },
        showStatusToast() {},
        translateStatusMessage(msg) { return msg; },
        hasAnyChatModeEnabled() { return false; },
    };
    windowObj.window = windowObj;
    const documentObj = {
        getElementById() { return null; },
        addEventListener() {},
        querySelector() { return null; },
        querySelectorAll() { return []; },
    };

    // Slice isAssistantTextResponseInFlight + snapshotInFlightFlags + waitForAssistantTurnEnd from real app-buttons.js
    const inflightStart = APP_BUTTONS_SOURCE.indexOf('    function isAssistantTextResponseInFlight(');
    const waitEnd = APP_BUTTONS_SOURCE.indexOf('    // ======================== init', inflightStart);
    assert.ok(inflightStart >= 0 && waitEnd > inflightStart);
    const buttonsCoreSlice = APP_BUTTONS_SOURCE.slice(inflightStart, waitEnd);

    // Slice markTextSubmissionRefused + forgetRefusedSubmission + rerouteToVisit lines from real app-buttons.js
    const refusedStart = APP_BUTTONS_SOURCE.indexOf('            function forgetRefusedSubmission()');
    const refusedEnd = APP_BUTTONS_SOURCE.indexOf('            if (isStickerPayload && isRealtimeVoiceBusy())', refusedStart);
    assert.ok(refusedStart >= 0 && refusedEnd > refusedStart);
    const refusedSlice = APP_BUTTONS_SOURCE.slice(refusedStart, refusedEnd);

    const markRefusedStart = APP_BUTTONS_SOURCE.indexOf('        mod.markTextSubmissionRefused = function markTextSubmissionRefused(');
    const markRefusedEnd = APP_BUTTONS_SOURCE.indexOf('        mod.sendAvatarDropPayload =', markRefusedStart);
    assert.ok(markRefusedStart >= 0 && markRefusedEnd > markRefusedStart);
    const markRefusedSlice = APP_BUTTONS_SOURCE.slice(markRefusedStart, markRefusedEnd);

    // Slice clearPendingRollbackForRequest & API_POLICY_VIOLATION from real app-websocket.js
    const wsRollbackStart = APP_WEBSOCKET_SOURCE.indexOf('    function clearPendingRollbackForRequest(');
    const wsRollbackEnd = APP_WEBSOCKET_SOURCE.indexOf('    function isNewUserIcebreakerMirrorTurnEnd(', wsRollbackStart);
    assert.ok(wsRollbackStart >= 0 && wsRollbackEnd > wsRollbackStart);
    const wsRollbackSlice = APP_WEBSOCKET_SOURCE.slice(wsRollbackStart, wsRollbackEnd);

    const policyStart = APP_WEBSOCKET_SOURCE.indexOf("if (statusCode === 'API_POLICY_VIOLATION') {");
    const policyEnd = APP_WEBSOCKET_SOURCE.indexOf('} else {', policyStart);
    assert.ok(policyStart >= 0 && policyEnd > policyStart);
    const policyBranchSlice = APP_WEBSOCKET_SOURCE.slice(policyStart, policyEnd) + '}';

    let setIntervalCalls = 0;
    const ctx = vm.createContext({
        window: windowObj,
        document: documentObj,
        S,
        CustomEvent: FakeCustomEvent,
        Date: FakeDate,
        console: { log() {}, warn() {}, error() {} },
        setTimeout: fakeSetTimeout,
        clearTimeout: fakeClearTimeout,
        setInterval: () => { setIntervalCalls += 1; return 1; },
        clearInterval() {},
    });

    const harness = vm.runInContext(
        `(function () {
            var mod = {};
            var sentTextSubmissions = [];
            var lastTurnRequestId = '';
            var lastSessionStartRequestId = '';
            ${buttonsCoreSlice}
            ${markRefusedSlice}
            function notifyStickerTurnState() {
                window.dispatchEvent(new CustomEvent('neko-sticker-turn-state'));
            }
            ${wsRollbackSlice}
            function triggerSendGuards(requestId, options, visitOwns, theaterOwns) {
                var reactOptimisticMessageId = 'opt-1';
                var startedTextSessionHere = true;
                var AUDIO_MESSAGE_VISIT_REROUTE = 'visit_reroute';
                function updateReactOptimisticMessageStatus() {}
                function visitOwnsComposerForAudioMessage() { return !!visitOwns; }
                function isTheaterOwningChat() { return !!theaterOwns; }
                ${refusedSlice}
                return true;
            }
            function triggerApiPolicyViolation(requestId) {
                var statusCode = 'API_POLICY_VIOLATION';
                var response = { request_id: requestId };
                var translatedMessage = 'blocked';
                function clearPendingPartialPolicyStatus() {}
                function appendAssistantStatusMessage() {}
                ${policyBranchSlice}
            }
            return {
                waitForAssistantTurnEnd: waitForAssistantTurnEnd,
                isAssistantTextResponseInFlight: isAssistantTextResponseInFlight,
                markTextSubmissionRefused: mod.markTextSubmissionRefused,
                seedSentSubmission: function (reqId, opensTurn) {
                    sentTextSubmissions.push({ requestId: reqId, messageId: 'm-' + reqId, startedSession: false });
                    if (opensTurn) lastTurnRequestId = reqId;
                },
                triggerSendGuards: triggerSendGuards,
                clearPendingRollbackForRequest: clearPendingRollbackForRequest,
                triggerApiPolicyViolation: triggerApiPolicyViolation,
            };
        })()`,
        ctx,
    );

    const flush = async () => {
        for (let i = 0; i < 6; i += 1) await Promise.resolve();
    };

    // Case 1: markTextSubmissionRefused (visit mode refuses ordinary text; also tests avatar-drop pure pendingTextTurnSubmitAt)
    S.pendingTextTurnSubmitAt = nowMs;
    windowObj._lastSubmittedRequestId = 'req-visit-refused';
    harness.seedSentSubmission('req-visit-refused', true);
    let res1 = null;
    const p1 = harness.waitForAssistantTurnEnd(15000).then((r) => { res1 = r; });
    harness.markTextSubmissionRefused('req-visit-refused');
    await flush();
    assert.equal(harness.isAssistantTextResponseInFlight(), false);
    assert.equal(res1, 'not_in_flight_event', 'markTextSubmissionRefused must resolve immediately without 15s timeout');
    await p1;

    // Case 2a: forgetRefusedSubmission on character switch before WS send
    windowObj._lastSubmittedRequestId = 'req-char-switch';
    let res2a = null;
    const p2a = harness.waitForAssistantTurnEnd(15000).then((r) => { res2a = r; });
    harness.triggerSendGuards('req-char-switch', { expectedCharacterName: 'OtherCatgirl' }, false, false);
    await flush();
    assert.equal(res2a, 'not_in_flight_event', 'forgetRefusedSubmission must resolve immediately');
    await p2a;

    // Case 2b: rerouteToVisit before WS send
    windowObj._lastSubmittedRequestId = 'req-visit-reroute';
    let res2b = null;
    const p2b = harness.waitForAssistantTurnEnd(15000).then((r) => { res2b = r; });
    harness.triggerSendGuards('req-visit-reroute', { rerouteToVisit: true }, true, false);
    await flush();
    assert.equal(res2b, 'not_in_flight_event', 'rerouteToVisit must resolve immediately');
    await p2b;

    // Case 3a: API_POLICY_VIOLATION (text submission with requestId + pendingTextTurnSubmitAt)
    S.pendingTextTurnSubmitAt = nowMs;
    windowObj._lastSubmittedRequestId = 'req-policy-text';
    let res3a = null;
    const p3a = harness.waitForAssistantTurnEnd(15000).then((r) => { res3a = r; });
    harness.triggerApiPolicyViolation('req-policy-text');
    await flush();
    assert.equal(res3a, 'not_in_flight_event', 'API_POLICY_VIOLATION (text) must resolve immediately');
    await p3a;

    // Case 3b: API_POLICY_VIOLATION (screenshot-only with empty _lastSubmittedRequestId and pendingTextTurnSubmitAt > 0)
    S.pendingTextTurnSubmitAt = nowMs;
    windowObj._lastSubmittedRequestId = '';
    let res3b = null;
    const p3b = harness.waitForAssistantTurnEnd(15000).then((r) => { res3b = r; });
    harness.triggerApiPolicyViolation('');
    await flush();
    assert.equal(res3b, 'not_in_flight_event', 'API_POLICY_VIOLATION (screenshot-only) must resolve immediately');
    await p3b;

    // Case 4a: system 'turn abandoned' on a realistic text submission (both _lastSubmittedRequestId
    // and fresh pendingTextTurnSubmitAt initialized independently): clearPendingRollbackForRequest
    // clears only the request ID, so wait stays pending while pendingTextTurnSubmitAt is fresh and
    // resolves cleanly once the 15s submit freshness window expires (zero polling).
    S.assistantTurnId = null;
    S.assistantTurnCompletedId = null;
    S.assistantTurnAwaitingBubble = false;
    S.pendingTextTurnSubmitAt = nowMs;
    windowObj._lastSubmittedRequestId = 'req-abandoned-with-ts';
    let res4a = null;
    const p4a = harness.waitForAssistantTurnEnd(20000).then((r) => { res4a = r; });
    harness.clearPendingRollbackForRequest('req-abandoned-with-ts');
    await flush();
    assert.equal(windowObj._lastSubmittedRequestId, '', 'turn abandoned must clear matching request ID');
    assert.equal(harness.isAssistantTextResponseInFlight(), true, 'fresh pendingTextTurnSubmitAt keeps wait active');
    assert.equal(res4a, null, 'must remain pending until pendingTextTurnSubmitAt freshness window expires');
    advanceTime(15001);
    await flush();
    assert.equal(harness.isAssistantTextResponseInFlight(), false);
    assert.equal(res4a, 'submit_window_expired', 'wait must resolve cleanly when submit freshness window expires');
    await p4a;

    // Case 4b: system 'turn abandoned' after first-chunk already cleared pendingTextTurnSubmitAt
    S.pendingTextTurnSubmitAt = 0;
    windowObj._lastSubmittedRequestId = 'req-abandoned-id-only';
    let res4b = null;
    const p4b = harness.waitForAssistantTurnEnd(15000).then((r) => { res4b = r; });
    harness.clearPendingRollbackForRequest('req-abandoned-id-only');
    await flush();
    assert.equal(res4b, 'not_in_flight_event', 'when submit timestamp is already cleared, turn abandoned resolves immediately');
    await p4b;

    assert.equal(setIntervalCalls, 0);
});

test('CR #3: sealTurnEnd, flushAndSealTurnEnd, and stopOutputOnSessionEnd preserve failed bubble status', () => {
    const h = createPipelineHarness({ mergeMessages: true });
    const pipeline = h.window.AssistantTurnPipeline;

    // 1) Dataset-tagged failed status bubble (matches app-websocket appendAssistantStatusMessage)
    pipeline.beginTurn({ turnId: 'turn-failed-preserve-1' });
    h.window.appendMessage('正常气泡内容', 'assistant', true, { turn_id: 'turn-failed-preserve-1' });
    const normalBubble = pipeline.getTurnBubbles()[0];
    const failedMsgId = 'msg-policy-failed-1';
    h.host.appendMessage({
        id: failedMsgId,
        role: 'assistant',
        turnId: 'turn-failed-preserve-1',
        blocks: [{ type: 'text', text: '内容策略拦截提示' }],
        status: 'failed',
    });
    const failedBubbleWithDataset = {
        dataset: { reactChatMessageId: failedMsgId, reactChatMessageStatus: 'failed' },
        textContent: '内容策略拦截提示',
    };
    pipeline.setTurnBubbles([normalBubble, failedBubbleWithDataset]);
    pipeline.flushAndSealTurnEnd('turn-failed-preserve-1');
    assert.equal(
        h.messages.find((m) => m.id === normalBubble.dataset.reactChatMessageId).status,
        'sent',
        'streaming bubble must transition to sent on flushAndSealTurnEnd',
    );
    assert.equal(
        h.messages.find((m) => m.id === failedMsgId).status,
        'failed',
        'failed bubble tagged via dataset must NOT be overwritten to sent',
    );

    // 2) Failed bubble without dataset.reactChatMessageStatus (resolved via host.getState().messages)
    pipeline.beginTurn({ turnId: 'turn-failed-preserve-2' });
    h.window.appendMessage('第二轮正常流式', 'assistant', true, { turn_id: 'turn-failed-preserve-2' });
    const normalBubble2 = pipeline.getTurnBubbles()[0];
    const failedMsgId2 = 'msg-policy-failed-2';
    h.host.appendMessage({
        id: failedMsgId2,
        role: 'assistant',
        turnId: 'turn-failed-preserve-2',
        blocks: [{ type: 'text', text: '仅在 host 状态中标记失败' }],
        status: 'failed',
    });
    const failedBubbleHostOnly = {
        dataset: { reactChatMessageId: failedMsgId2 },
        textContent: '仅在 host 状态中标记失败',
    };
    pipeline.setTurnBubbles([normalBubble2, failedBubbleHostOnly]);
    pipeline.sealTurnEnd('turn-failed-preserve-2');
    assert.equal(h.messages.find((m) => m.id === normalBubble2.dataset.reactChatMessageId).status, 'sent');
    assert.equal(
        h.messages.find((m) => m.id === failedMsgId2).status,
        'failed',
        'failed bubble resolved from host state must stay failed on sealTurnEnd',
    );

    // 3) stopOutputOnSessionEnd also preserves failed status while finalizing streaming bubbles
    pipeline.beginTurn({ turnId: 'turn-failed-preserve-3' });
    h.window.appendMessage('会话结束前流式', 'assistant', true, { turn_id: 'turn-failed-preserve-3' });
    const normalBubble3 = pipeline.getTurnBubbles()[0];
    const failedMsgId3 = 'msg-policy-failed-3';
    h.host.appendMessage({
        id: failedMsgId3,
        role: 'assistant',
        turnId: 'turn-failed-preserve-3',
        blocks: [{ type: 'text', text: '会话结束前已失败' }],
        status: 'failed',
    });
    pipeline.setTurnBubbles([
        normalBubble3,
        { dataset: { reactChatMessageId: failedMsgId3, reactChatMessageStatus: 'failed' } },
    ]);
    pipeline.stopOutputOnSessionEnd('session_end_test');
    assert.equal(h.messages.find((m) => m.id === normalBubble3.dataset.reactChatMessageId).status, 'sent');
    assert.equal(
        h.messages.find((m) => m.id === failedMsgId3).status,
        'failed',
        'stopOutputOnSessionEnd must preserve failed status',
    );
});

test('CR #5: switch rollback restores appState assistantTurn lifecycle for unsealed turns without fabricating sealed turn IDs', () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    const S = h.window.appState;

    // 1) Unsealed in-flight turn: capture -> emitAssistantSpeechCancel clears S -> reset -> rollback restores S
    S.assistantTurnId = 'turn-unsealed-cr5';
    S.assistantPendingTurnServerId = 'srv-cr5';
    S.assistantTurnAwaitingBubble = true;
    S.assistantTurnRequestId = 'req-cr5';
    pipeline.beginTurn({ turnId: 'turn-unsealed-cr5' });
    h.window.appendMessage('正在流式回复中', 'assistant', true, { turn_id: 'turn-unsealed-cr5' });

    const snap = pipeline.captureSwitchSnapshot();
    assert.equal(snap.assistantTurnId, 'turn-unsealed-cr5');
    assert.equal(snap.assistantPendingTurnServerId, 'srv-cr5');
    assert.equal(snap.assistantTurnAwaitingBubble, true);
    assert.equal(snap.assistantTurnRequestId, 'req-cr5');

    // Simulate switch start clearing appState lifecycle + pipeline
    S.assistantTurnId = null;
    S.assistantPendingTurnServerId = null;
    S.assistantTurnAwaitingBubble = false;
    S.assistantTurnRequestId = null;
    pipeline.reset('character-switch');

    assert.equal(pipeline.restoreSwitchSnapshot(snap), true);
    assert.equal(S.assistantTurnId, 'turn-unsealed-cr5', 'unsealed turn rollback must restore S.assistantTurnId');
    assert.equal(S.assistantPendingTurnServerId, 'srv-cr5');
    assert.equal(S.assistantTurnAwaitingBubble, true);
    assert.equal(S.assistantTurnRequestId, 'req-cr5');

    // 2) If a newer turn already started before rollback, restoreSwitchSnapshot must refuse and NOT clobber it
    S.assistantTurnId = 'turn-newer-owner';
    S.assistantPendingTurnServerId = 'srv-newer';
    S.assistantTurnAwaitingBubble = false;
    S.assistantTurnRequestId = 'req-newer';
    pipeline.reset('character-switch');
    assert.equal(pipeline.restoreSwitchSnapshot(snap), false, 'rollback must abort when a newer turn owns appState');
    assert.equal(S.assistantTurnId, 'turn-newer-owner', 'must not overwrite newer active turn');
    assert.equal(S.assistantPendingTurnServerId, 'srv-newer');
    assert.equal(S.assistantTurnRequestId, 'req-newer');

    // 3) Sealed turn with cleared S.assistantTurnId must NOT fabricate an active S.assistantTurnId on rollback
    pipeline.beginTurn({ turnId: 'turn-sealed-cr5' });
    h.window.appendMessage('已封口文本', 'assistant', true, { turn_id: 'turn-sealed-cr5' });
    pipeline.sealTurnEnd('turn-sealed-cr5');
    S.assistantTurnId = null;
    S.assistantPendingTurnServerId = null;
    S.assistantTurnAwaitingBubble = false;
    S.assistantTurnRequestId = null;
    const sealedSnap = pipeline.captureSwitchSnapshot();
    pipeline.reset('character-switch');
    assert.equal(pipeline.restoreSwitchSnapshot(sealedSnap), true);
    assert.equal(S.assistantTurnId, null, 'sealed turn rollback must not fabricate S.assistantTurnId');
});

test('CR Arch #1: switch rollback suppresses revoked minigame compact caption while still restoring ordinary turns', () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    let hostCaption = null;
    h.host.setCompactCaption = (cap) => {
        hostCaption = cap ? { ...cap } : null;
        return hostCaption;
    };
    h.host.getCompactCaption = () => (hostCaption ? { ...hostCaption } : null);

    // 1) Mirrored minigame turn starts -> caption emitted -> switch starts -> game window closes -> switch rolls back
    h.window.dispatchEvent(new h.context.CustomEvent('neko-assistant-turn-start', {
        detail: {
            turnId: 'turn-game-mirror-1',
            meta: { source: 'game_llm', mirror: { session_id: 'gomoku-sess-42' } },
        },
    }));
    pipeline.beginTurn({ turnId: 'turn-game-mirror-1' });
    h.window.appendMessage('这一步我下在天元！', 'assistant', true, {
        turn_id: 'turn-game-mirror-1',
        ui_enabled: false,
        tts_enabled: true,
    });
    assert.ok(hostCaption && hostCaption.text === '这一步我下在天元！');

    const gameSnap = pipeline.captureSwitchSnapshot();
    assert.equal(gameSnap.captionGameSessionId, 'gomoku-sess-42');

    pipeline.reset('character-switch');
    assert.equal(hostCaption, null);

    // Minigame window closes during failed switch attempt
    h.window.dispatchEvent(new h.context.CustomEvent('neko-game-window-state-change', {
        detail: { action: 'closed', sessionId: 'gomoku-sess-42', gameType: 'gomoku' },
    }));

    const eventsBeforeRollback = h.captionEvents.length;
    assert.equal(pipeline.restoreSwitchSnapshot(gameSnap), true);
    assert.equal(hostCaption, null, 'revoked minigame caption must NOT be re-published to store on rollback');
    assert.equal(
        h.captionEvents.length,
        eventsBeforeRollback,
        'revoked minigame caption must NOT emit replay events on rollback',
    );

    // 2) Ordinary non-game turn caption MUST still restore even if an unrelated game window closed
    h.window.appState.assistantTurnId = 'turn-ordinary-after-game';
    h.window.dispatchEvent(new h.context.CustomEvent('neko-assistant-turn-start', {
        detail: { turnId: 'turn-ordinary-after-game' },
    }));
    pipeline.beginTurn({ turnId: 'turn-ordinary-after-game' });
    h.window.appendMessage('普通聊天的口播字幕。', 'assistant', true, {
        turn_id: 'turn-ordinary-after-game',
        ui_enabled: false,
        tts_enabled: true,
    });
    const ordinarySnap = pipeline.captureSwitchSnapshot();
    assert.equal(ordinarySnap.captionGameSessionId, '');
    h.window.appState.assistantTurnId = null;
    pipeline.reset('character-switch');
    h.window.dispatchEvent(new h.context.CustomEvent('neko-game-window-state-change', {
        detail: { action: 'closed', sessionId: 'unrelated-game-99', gameType: 'gomoku' },
    }));

    const eventsBeforeOrdinaryRollback = h.captionEvents.length;
    assert.equal(pipeline.restoreSwitchSnapshot(ordinarySnap), true);
    assert.ok(hostCaption && hostCaption.text === '普通聊天的口播字幕。', 'ordinary turn caption must still restore');
    assert.ok(h.captionEvents.length > eventsBeforeOrdinaryRollback);

    // 3) Per-session game close isolation: a late close for game session B must NOT revoke active game session A
    h.window.appState.assistantTurnId = 'turn-game-A';
    h.window.dispatchEvent(new h.context.CustomEvent('neko-assistant-turn-start', {
        detail: {
            turnId: 'turn-game-A',
            meta: { source: 'game_llm', mirror: { session_id: 'game-sess-A' } },
        },
    }));
    pipeline.beginTurn({ turnId: 'turn-game-A' });
    h.window.appendMessage('A 局还没关，字幕应该保住！', 'assistant', true, {
        turn_id: 'turn-game-A',
        ui_enabled: false,
        tts_enabled: true,
    });
    const snapA = pipeline.captureSwitchSnapshot();
    h.window.appState.assistantTurnId = null;
    pipeline.reset('character-switch');
    h.window.dispatchEvent(new h.context.CustomEvent('neko-game-window-state-change', {
        detail: { action: 'closed', sessionId: 'game-sess-B-late', gameType: 'gomoku' },
    }));
    assert.equal(pipeline.restoreSwitchSnapshot(snapA), true);
    assert.ok(
        hostCaption && hostCaption.text === 'A 局还没关，字幕应该保住！',
        'closing an unrelated named game session B must not revoke game session A caption',
    );
});

test('adv-desktop P1 #1 & #2: early/post-clear rollback never clobbers newer turns or resurrects sealed/completed turn lifecycle', () => {
    const earlyStartAnchor = '            const wsClosed = typeof WebSocket !== \'undefined\' ? WebSocket.CLOSED : 3;';
    const earlyEndAnchor = '            chatUiClearedForSwitch = false;';
    const earlyStart = APP_CHARACTER_SOURCE.indexOf(earlyStartAnchor);
    const earlyEnd = APP_CHARACTER_SOURCE.indexOf(earlyEndAnchor, earlyStart);
    assert.ok(earlyStart >= 0 && earlyEnd > earlyStart, 'failed to slice app-character early rollback block');
    const earlyRollbackSlice = APP_CHARACTER_SOURCE.slice(earlyStart, earlyEnd);

    const mergeStartAnchor = '            if (previousChatTurnState && typeof previousChatTurnState === \'object\' && previousAssistantTurnLifecycle) {';
    const mergeEndAnchor = '            chatUiClearedForSwitch = true;';
    const mergeStart = APP_CHARACTER_SOURCE.indexOf(mergeStartAnchor);
    const mergeEnd = APP_CHARACTER_SOURCE.indexOf(mergeEndAnchor, mergeStart);
    assert.ok(mergeStart >= 0 && mergeEnd > mergeStart, 'failed to slice app-character lifecycle merge block');
    const mergeSlice = APP_CHARACTER_SOURCE.slice(mergeStart, mergeEnd);

    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    const S = h.window.appState;
    const oldSocket = { id: 'old-sock' };

    const runner = vm.runInNewContext(
        `(function () {
            function runEarlyRollback(previousAssistantTurnLifecycle) {
                var chatUiClearedForSwitch = false;
                var _switchOldSocket = oldSocket;
                ${earlyRollbackSlice}
            }
            function runLifecycleMerge(previousChatTurnState, previousAssistantTurnLifecycle) {
                var _switchOldSocket = oldSocket;
                ${mergeSlice}
                return previousChatTurnState;
            }
            return { runEarlyRollback: runEarlyRollback, runLifecycleMerge: runLifecycleMerge };
        })()`,
        { window: h.window, S, oldSocket, String },
    );

    const oldLifecycle = {
        assistantTurnId: 'turn-old',
        assistantPendingTurnServerId: 'srv-old',
        assistantTurnAwaitingBubble: true,
        assistantTurnRequestId: 'req-old',
    };

    // PROBE 1A: Early rollback when pipeline already switched to 'turn-new' must NOT clobber S back to 'turn-old'
    S.socket = oldSocket;
    S.assistantTurnId = null;
    S.assistantPendingTurnServerId = null;
    S.assistantTurnAwaitingBubble = false;
    S.assistantTurnRequestId = null;
    S.assistantTurnCompletedId = null;
    S.assistantTurnSettledId = null;
    pipeline.beginTurn({ turnId: 'turn-new' });
    runner.runEarlyRollback(oldLifecycle);
    assert.equal(S.assistantTurnId, null, 'early rollback must read pipeline.getSnapshot().turnId and skip mismatched turn');
    assert.equal(S.assistantTurnAwaitingBubble, false, 'must not resurrect awaitingBubble for superseded turn');

    // PROBE 1B: Early rollback when turn-old was already sealed/completed must NOT resurrect awaitingBubble
    pipeline.beginTurn({ turnId: 'turn-old' });
    pipeline.sealTurnEnd('turn-old');
    S.assistantTurnCompletedId = 'turn-old';
    runner.runEarlyRollback(oldLifecycle);
    assert.equal(S.assistantTurnId, null, 'early rollback must not resurrect sealed turnId');
    assert.equal(S.assistantTurnAwaitingBubble, false, 'early rollback must not resurrect awaitingBubble on sealed turn');

    // Positive early rollback: unsealed matching turn-old restores all 4 fields cleanly
    S.assistantTurnCompletedId = null;
    pipeline.beginTurn({ turnId: 'turn-old' });
    runner.runEarlyRollback(oldLifecycle);
    assert.equal(S.assistantTurnId, 'turn-old');
    assert.equal(S.assistantPendingTurnServerId, 'srv-old');
    assert.equal(S.assistantTurnAwaitingBubble, true);
    assert.equal(S.assistantTurnRequestId, 'req-old');

    // PROBE 2A: Post-clear merge AND restoreSwitchSnapshot must NEVER resurrect lifecycle on endSealed snapshot
    S.assistantTurnId = null;
    S.assistantPendingTurnServerId = null;
    S.assistantTurnAwaitingBubble = false;
    S.assistantTurnRequestId = null;
    pipeline.beginTurn({ turnId: 'turn-old' });
    pipeline.sealTurnEnd('turn-old');
    const sealedSnap = runner.runLifecycleMerge(pipeline.captureSwitchSnapshot(), oldLifecycle);
    assert.equal(sealedSnap.endSealed, true);
    assert.equal(sealedSnap.assistantTurnId, null, 'app-character merge must skip endSealed snapshots');
    assert.equal(sealedSnap.assistantTurnAwaitingBubble, false);
    // Even if a caller manually passes a polluted endSealed snapshot directly to restoreSwitchSnapshot:
    const pollutedSealedSnap = Object.assign({}, sealedSnap, oldLifecycle);
    pipeline.reset('character-switch');
    assert.equal(pipeline.restoreSwitchSnapshot(pollutedSealedSnap), true);
    assert.equal(S.assistantTurnId, null, 'restoreSwitchSnapshot must block lifecycle resurrection when endSealed');
    assert.equal(S.assistantTurnAwaitingBubble, false);

    // PROBE 2B: Post-clear merge AND restoreSwitchSnapshot must NEVER mix turn-old lifecycle into turn-2 snapshot
    pipeline.beginTurn({ turnId: 'turn-2' });
    const turn2Snap = runner.runLifecycleMerge(pipeline.captureSwitchSnapshot(), oldLifecycle);
    assert.equal(turn2Snap.turnId, 'turn-2');
    assert.equal(turn2Snap.assistantTurnId, null, 'app-character merge must skip mismatched turn-old lifecycle');
    const pollutedCrossTurnSnap = Object.assign({}, turn2Snap, oldLifecycle);
    pipeline.reset('character-switch');
    assert.equal(pipeline.restoreSwitchSnapshot(pollutedCrossTurnSnap), true);
    assert.equal(S.assistantTurnId, 'turn-2', 'restoreSwitchSnapshot must keep _state.turnId instead of conflicting snapshot.assistantTurnId');
    assert.equal(S.assistantTurnAwaitingBubble, false, 'must not copy mismatched turn awaitingBubble');
    assert.equal(S.assistantPendingTurnServerId, null, 'must not copy mismatched turn pending server ID');
});

test('R4 CR pc=4958882766 & Arch Finding: closed old WebSocket never restores active turn, unsealed turn never reschedules GalGame', () => {
    const fnStartAnchor = '        const restorePreviousChatUi = () => {';
    const fnEndAnchor = '        // try 体里 line 486';
    const fnStart = APP_CHARACTER_SOURCE.indexOf(fnStartAnchor);
    const fnEnd = APP_CHARACTER_SOURCE.indexOf(fnEndAnchor, fnStart);
    assert.ok(fnStart >= 0 && fnEnd > fnStart, 'failed to slice restorePreviousChatUi from app-character.js');
    const restoreFnSlice = APP_CHARACTER_SOURCE.slice(fnStart, fnEnd);

    const h = createPipelineHarness({ mergeMessages: false });
    const S = h.window.appState;
    const WebSocketMock = { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 };

    function makeRunner(state) {
        return vm.runInNewContext(
            `(function () {
                var switchHasCommitted = false;
                var _switchOldSocket = state._switchOldSocket;
                var chatUiClearedForSwitch = state.chatUiClearedForSwitch;
                var previousDocumentTitle = 'Old Title';
                var previousReactSwitchSnapshot = state.previousReactSwitchSnapshot;
                var previousReactMessages = state.previousReactMessages;
                var previousChatTurnState = state.previousChatTurnState;
                var previousAssistantTurnLifecycle = state.previousAssistantTurnLifecycle;
                ${restoreFnSlice}
                return { run: restorePreviousChatUi };
            })()`,
            {
                window: h.window,
                document: { title: 'New Title' },
                console: { warn() {} },
                S,
                WebSocket: WebSocketMock,
                String,
                Array,
                Set,
                state,
            },
        );
    }

    const oldLifecycle = {
        assistantTurnId: 'turn-dead-ws',
        assistantPendingTurnServerId: 'srv-dead-ws',
        assistantTurnAwaitingBubble: true,
        assistantTurnRequestId: 'req-dead-ws',
    };

    // 1) Early failure with S.socket === null and _switchOldSocket CLOSED/CLOSING must NOT restore active turn
    for (const deadReadyState of [WebSocketMock.CLOSING, WebSocketMock.CLOSED]) {
        S.socket = null;
        S.assistantTurnId = null;
        S.assistantPendingTurnServerId = null;
        S.assistantTurnAwaitingBubble = false;
        S.assistantTurnRequestId = null;
        h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-dead-ws' });
        makeRunner({
            _switchOldSocket: { readyState: deadReadyState },
            chatUiClearedForSwitch: false,
            previousAssistantTurnLifecycle: oldLifecycle,
            previousReactSwitchSnapshot: null,
            previousReactMessages: null,
            previousChatTurnState: null,
        }).run();
        assert.equal(S.assistantTurnId, null, `readyState=${deadReadyState} must not restore assistantTurnId`);
        assert.equal(S.assistantTurnAwaitingBubble, false, `readyState=${deadReadyState} must not restore awaitingBubble`);
    }

    // 2) Post-clear failure with S.socket === null and _switchOldSocket CLOSED:
    //    history messages restore, but restoreTurnLifecycle=false, rescheduleGalgame=false, pipeline NOT restored
    let hostRestoreCalls = [];
    let pipelineRestoreCalls = 0;
    const origPipelineRestore = h.window.AssistantTurnPipeline.restoreSwitchSnapshot;
    h.window.AssistantTurnPipeline.reset('character-switch');
    h.window.AssistantTurnPipeline.restoreSwitchSnapshot = (snap) => {
        pipelineRestoreCalls += 1;
        return origPipelineRestore(snap);
    };
    h.window.reactChatWindowHost = {
        restoreSwitchSnapshot(snap, opts) {
            hostRestoreCalls.push({ snap, opts });
        },
    };
    const fakeReactSnap = { messages: [{ id: 'm1', role: 'assistant', status: 'sent' }] };
    S.socket = null;
    makeRunner({
        _switchOldSocket: { readyState: WebSocketMock.CLOSED },
        chatUiClearedForSwitch: true,
        previousAssistantTurnLifecycle: oldLifecycle,
        previousReactSwitchSnapshot: fakeReactSnap,
        previousReactMessages: null,
        previousChatTurnState: { turnId: 'turn-dead-ws', endSealed: false, assistantTurnId: 'turn-dead-ws' },
    }).run();
    assert.equal(hostRestoreCalls.length, 1, 'history messages must still restore when old socket closed');
    assert.deepEqual({ ...hostRestoreCalls[0].opts }, {
        rescheduleGalgame: false,
        restoreTurnLifecycle: false,
    }, 'closed old socket must disable both GalGame reschedule and turnLifecycle restore');
    assert.equal(pipelineRestoreCalls, 0, 'closed old socket must not restore active turn into pipeline');

    // 3) Post-clear failure with S.socket === null and _switchOldSocket OPEN, UNSEALED turn:
    //    restores active turn + turnLifecycle, but MUST NOT reschedule GalGame prematurely
    hostRestoreCalls = [];
    pipelineRestoreCalls = 0;
    h.window.AssistantTurnPipeline.reset('character-switch');
    makeRunner({
        _switchOldSocket: { readyState: WebSocketMock.OPEN },
        chatUiClearedForSwitch: true,
        previousAssistantTurnLifecycle: oldLifecycle,
        previousReactSwitchSnapshot: fakeReactSnap,
        previousReactMessages: null,
        previousChatTurnState: { turnId: 'turn-live-unsealed', endSealed: false, assistantTurnId: 'turn-live-unsealed' },
    }).run();
    assert.equal(hostRestoreCalls.length, 1);
    assert.deepEqual({ ...hostRestoreCalls[0].opts }, {
        rescheduleGalgame: false,
        restoreTurnLifecycle: true,
    }, 'unsealed active turn must restore turnLifecycle without triggering premature GalGame fetch');
    assert.equal(pipelineRestoreCalls, 1, 'live open socket must restore active unsealed turn into pipeline');

    // 3b) Awaiting-bubble turn (turnId null, assistantTurnAwaitingBubble true, endSealed false) also blocks GalGame
    hostRestoreCalls = [];
    pipelineRestoreCalls = 0;
    h.window.AssistantTurnPipeline.reset('character-switch');
    makeRunner({
        _switchOldSocket: { readyState: WebSocketMock.OPEN },
        chatUiClearedForSwitch: true,
        previousAssistantTurnLifecycle: oldLifecycle,
        previousReactSwitchSnapshot: fakeReactSnap,
        previousReactMessages: null,
        previousChatTurnState: { turnId: null, endSealed: false, assistantTurnId: 'turn-awaiting', assistantTurnAwaitingBubble: true },
    }).run();
    assert.equal(hostRestoreCalls.length, 1);
    assert.deepEqual({ ...hostRestoreCalls[0].opts }, {
        rescheduleGalgame: false,
        restoreTurnLifecycle: true,
    }, 'awaiting-bubble turn must restore turnLifecycle without triggering premature GalGame fetch');
    assert.equal(pipelineRestoreCalls, 1);

    // 4) Post-clear failure with S.socket === null and _switchOldSocket OPEN, SEALED turn:
    //    restores turn + turnLifecycle AND allows GalGame reschedule
    hostRestoreCalls = [];
    pipelineRestoreCalls = 0;
    h.window.AssistantTurnPipeline.reset('character-switch');
    makeRunner({
        _switchOldSocket: { readyState: WebSocketMock.OPEN },
        chatUiClearedForSwitch: true,
        previousAssistantTurnLifecycle: null,
        previousReactSwitchSnapshot: fakeReactSnap,
        previousReactMessages: null,
        previousChatTurnState: { turnId: 'turn-live-sealed', endSealed: true },
    }).run();
    assert.equal(hostRestoreCalls.length, 1);
    assert.deepEqual({ ...hostRestoreCalls[0].opts }, {
        rescheduleGalgame: true,
        restoreTurnLifecycle: true,
    }, 'sealed turn on open old socket must allow GalGame reschedule');
    assert.equal(pipelineRestoreCalls, 1);
});

test('R4 CR pc=4958882774: closing minigame BEFORE character switch keeps its caption revoked across rollback without blocking ordinary or other game turns', () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    let hostCaption = null;
    const hostCaptionWrites = [];
    const replayEvents = [];

    h.window.reactChatWindowHost = Object.assign({}, h.window.reactChatWindowHost || {}, {
        getCompactCaption: () => hostCaption,
        setCompactCaption: (cap) => {
            hostCaption = cap;
            hostCaptionWrites.push(cap);
        },
        getCompactCaptionGameSessionId: () => '',
        isCompactCaptionGameSessionRevoked: () => false,
    });
    h.window.addEventListener('neko-compact-caption-update', (ev) => {
        if (ev && ev.detail && ev.detail.__replay === true) {
            replayEvents.push(ev.detail);
        }
    });

    // 1) Game turn T1 emits caption -> populates both host and adapter local captionSegments
    h.window.dispatchEvent({
        type: 'neko-assistant-turn-start',
        detail: {
            turnId: 'turn-preclose-game',
            meta: { source: 'game_route', mirror: { session_id: 'sess-preclose' } },
        },
    });
    pipeline.beginTurn({ turnId: 'turn-preclose-game' });
    h.window.appendMessage('足球进啦！', 'assistant', true, {
        turn_id: 'turn-preclose-game',
        ui_enabled: false,
        tts_enabled: true,
    });
    assert.ok(hostCaption && hostCaption.turnId === 'turn-preclose-game');

    // 2) User closes the game BEFORE switching character (host clears caption, adapter records turn revocation)
    hostCaption = null;
    hostCaptionWrites.length = 0;
    replayEvents.length = 0;
    h.window.dispatchEvent({
        type: 'neko-game-window-state-change',
        detail: { action: 'closed', sessionId: 'sess-preclose', gameType: 'soccer' },
    });

    // 3) User switches character -> captureSwitchSnapshot -> clear -> rollback
    const preclosedSnap = pipeline.captureSwitchSnapshot();
    assert.equal(preclosedSnap.captionRevokedByGameClose, true);
    assert.equal(preclosedSnap.compactCaption, null);
    pipeline.reset('character-switch');
    // Even if the same game session re-opens before rollback without starting a new turn, T1 stays revoked
    h.window.dispatchEvent({
        type: 'neko-game-window-state-change',
        detail: { action: 'opened', sessionId: 'sess-preclose', gameType: 'soccer' },
    });
    assert.ok(hostCaptionWrites.every((w) => w === null), 'switch reset may only clear host caption with null');
    hostCaptionWrites.length = 0;
    replayEvents.length = 0;
    assert.equal(pipeline.restoreSwitchSnapshot(preclosedSnap), true);
    assert.equal(hostCaption, null, 'rollback must NOT write revoked pre-closed game caption back to host');
    assert.equal(hostCaptionWrites.length, 0, 'rollback must NOT invoke host.setCompactCaption for revoked game turn');
    assert.equal(replayEvents.length, 0, 'rollback must NOT dispatch replay events for revoked game turn');

    // 4) Ordinary chat turn after closed game STILL restores cleanly
    h.window.appState.assistantTurnId = 'turn-ordinary-after-close';
    h.window.dispatchEvent({
        type: 'neko-assistant-turn-start',
        detail: { turnId: 'turn-ordinary-after-close', meta: { source: 'chat' } },
    });
    pipeline.beginTurn({ turnId: 'turn-ordinary-after-close' });
    h.window.appendMessage('普通聊天回复', 'assistant', true, {
        turn_id: 'turn-ordinary-after-close',
        ui_enabled: false,
        tts_enabled: true,
    });
    const ordinarySnap = pipeline.captureSwitchSnapshot();
    assert.equal(ordinarySnap.captionRevokedByGameClose, false);
    hostCaption = null;
    hostCaptionWrites.length = 0;
    replayEvents.length = 0;
    pipeline.reset('character-switch');
    assert.equal(pipeline.restoreSwitchSnapshot(ordinarySnap), true);
    assert.ok(hostCaption && hostCaption.turnId === 'turn-ordinary-after-close', 'ordinary chat caption must still restore');
    assert.equal(replayEvents.length, 1);

    // 5) Another game session (sess-other) STILL restores cleanly
    h.window.appState.assistantTurnId = 'turn-other-game';
    h.window.dispatchEvent({
        type: 'neko-game-window-state-change',
        detail: { action: 'opened', sessionId: 'sess-other', gameType: 'chess' },
    });
    h.window.dispatchEvent({
        type: 'neko-assistant-turn-start',
        detail: {
            turnId: 'turn-other-game',
            meta: { source: 'game_route', mirror: { session_id: 'sess-other' } },
        },
    });
    pipeline.beginTurn({ turnId: 'turn-other-game' });
    h.window.appendMessage('轮到我走棋了', 'assistant', true, {
        turn_id: 'turn-other-game',
        ui_enabled: false,
        tts_enabled: true,
    });
    const otherGameSnap = pipeline.captureSwitchSnapshot();
    assert.equal(otherGameSnap.captionRevokedByGameClose, false);
    hostCaption = null;
    hostCaptionWrites.length = 0;
    replayEvents.length = 0;
    pipeline.reset('character-switch');
    assert.equal(pipeline.restoreSwitchSnapshot(otherGameSnap), true);
    assert.ok(hostCaption && hostCaption.turnId === 'turn-other-game', 'other open game caption must still restore');
    assert.equal(replayEvents.length, 1);
});

test('Greptile P2 pc=4959369315: closed old WS still restores completed spoken-only compact caption without resurrecting active turn', () => {
    const fnStartAnchor = '        const restorePreviousChatUi = () => {';
    const fnEndAnchor = '        // try 体里 line 486';
    const fnStart = APP_CHARACTER_SOURCE.indexOf(fnStartAnchor);
    const fnEnd = APP_CHARACTER_SOURCE.indexOf(fnEndAnchor, fnStart);
    assert.ok(fnStart >= 0 && fnEnd > fnStart, 'failed to slice restorePreviousChatUi from app-character.js');
    const restoreFnSlice = APP_CHARACTER_SOURCE.slice(fnStart, fnEnd);

    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    const S = h.window.appState;
    const WebSocketMock = { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 };

    let hostCaption = null;
    const hostCaptionWrites = [];
    const replayEvents = [];
    const hostRestoreCalls = [];

    h.window.reactChatWindowHost = Object.assign({}, h.window.reactChatWindowHost || {}, {
        getCompactCaption: () => hostCaption,
        setCompactCaption: (cap) => {
            hostCaption = cap;
            hostCaptionWrites.push(cap);
        },
        restoreSwitchSnapshot: (snap, opts) => {
            hostRestoreCalls.push({ snap, opts });
        },
    });
    h.window.addEventListener('neko-compact-caption-update', (ev) => {
        if (ev && ev.detail && ev.detail.__replay === true) {
            replayEvents.push(ev.detail);
        }
    });

    function runRestore(state) {
        return vm.runInNewContext(
            `(function () {
                var switchHasCommitted = false;
                var _switchOldSocket = state._switchOldSocket;
                var chatUiClearedForSwitch = true;
                var previousDocumentTitle = 'Old Title';
                var previousReactSwitchSnapshot = state.previousReactSwitchSnapshot;
                var previousReactMessages = null;
                var previousChatTurnState = state.previousChatTurnState;
                var previousAssistantTurnLifecycle = state.previousAssistantTurnLifecycle || null;
                ${restoreFnSlice}
                restorePreviousChatUi();
            })()`,
            {
                window: h.window,
                document: { title: 'New Title' },
                console: { warn() {} },
                S,
                WebSocket: WebSocketMock,
                String,
                Array,
                Set,
                state,
            },
        );
    }

    // 1) Completed spoken-only turn (no message rows, endSealed=true), old WS CLOSED during failed switch
    pipeline.beginTurn({ turnId: 'turn-spoken-done' });
    h.window.appendMessage('这是一段纯口播的完整回复。', 'assistant', true, {
        turn_id: 'turn-spoken-done',
        ui_enabled: false,
        tts_enabled: true,
    });
    pipeline.sealTurnEnd('turn-spoken-done');
    const completedSpokenSnap = pipeline.captureSwitchSnapshot();
    assert.equal(completedSpokenSnap.endSealed, true);
    assert.ok(completedSpokenSnap.compactCaption && completedSpokenSnap.compactCaption.turnId === 'turn-spoken-done');

    // Switch clears state and retires socket; old WS closes before rollback
    pipeline.reset('character-switch');
    hostCaption = null;
    hostCaptionWrites.length = 0;
    replayEvents.length = 0;
    hostRestoreCalls.length = 0;
    S.socket = null;
    S.assistantTurnId = null;
    S.assistantPendingTurnServerId = null;
    S.assistantTurnAwaitingBubble = false;

    runRestore({
        _switchOldSocket: { readyState: WebSocketMock.CLOSED },
        previousReactSwitchSnapshot: { messages: [] },
        previousChatTurnState: completedSpokenSnap,
    });

    assert.equal(hostRestoreCalls.length, 1);
    assert.deepEqual({ ...hostRestoreCalls[0].opts }, {
        rescheduleGalgame: false,
        restoreTurnLifecycle: false,
    });
    assert.equal(pipeline.hasActiveTurnState(), false, 'captionOnly restore must NOT resurrect pipeline active turn state');
    assert.equal(S.assistantTurnId, null, 'captionOnly restore must NOT resurrect S.assistantTurnId');
    assert.ok(hostCaption && hostCaption.turnId === 'turn-spoken-done', 'completed spoken-only caption must be restored');
    assert.equal(hostCaption.text, '这是一段纯口播的完整回复。');
    assert.equal(hostCaption.isEnded, true);
    assert.equal(hostCaption.isTurnEnded, true);
    assert.equal(replayEvents.length, 1);
    assert.equal(replayEvents[0].isEnded, true);
    assert.equal(replayEvents[0].isTurnEnded, true);

    // 1b) Consecutive second failed switch after captionOnly restore STILL captures & restores the detached completed caption
    const secondSnap = pipeline.captureSwitchSnapshot();
    assert.equal(secondSnap.turnId, null, 'pipeline remains idle after captionOnly restore');
    assert.ok(
        secondSnap.compactCaption
        && secondSnap.compactCaption.turnId === 'turn-spoken-done'
        && secondSnap.compactCaption.isTurnEnded === true,
        'captureSwitchSnapshot must preserve detached completed host caption across consecutive failed switches',
    );
    pipeline.reset('character-switch');
    hostCaption = null;
    replayEvents.length = 0;
    runRestore({
        _switchOldSocket: { readyState: WebSocketMock.CLOSED },
        previousReactSwitchSnapshot: { messages: [] },
        previousChatTurnState: secondSnap,
    });
    assert.equal(pipeline.hasActiveTurnState(), false);
    assert.ok(hostCaption && hostCaption.turnId === 'turn-spoken-done' && hostCaption.isTurnEnded === true);
    assert.equal(replayEvents.length, 1);

    // 2) Minimal completed snapshot without compactCaption falls back to spokenText without mutating pipeline state
    hostCaption = null;
    hostCaptionWrites.length = 0;
    replayEvents.length = 0;
    const minimalSnap = {
        turnId: 'turn-spoken-minimal',
        endSealed: true,
        spokenText: '兜底口播完成句。',
        spokenSplit: true,
        fullText: '',
        compactCaption: null,
    };
    assert.equal(pipeline.restoreSwitchSnapshot(minimalSnap, { captionOnly: true }), true);
    assert.equal(pipeline.hasActiveTurnState(), false);
    assert.ok(hostCaption && hostCaption.turnId === 'turn-spoken-minimal' && hostCaption.text === '兜底口播完成句。');
    assert.equal(hostCaption.isEnded, true);
    assert.equal(hostCaption.isTurnEnded, true);

    // 3) Unsealed turn refuses captionOnly restore even if called directly
    hostCaption = null;
    replayEvents.length = 0;
    assert.equal(
        pipeline.restoreSwitchSnapshot(
            Object.assign({}, completedSpokenSnap, { endSealed: false }),
            { captionOnly: true },
        ),
        false,
        'captionOnly must refuse unsealed turns',
    );
    assert.equal(hostCaption, null);

    // 4) Revoked game caption stays suppressed under captionOnly
    assert.equal(
        pipeline.restoreSwitchSnapshot(
            Object.assign({}, completedSpokenSnap, { captionRevokedByGameClose: true }),
            { captionOnly: true },
        ),
        false,
        'captionOnly must respect game-close caption revocation',
    );
    assert.equal(hostCaption, null);

    // 5) When a new WebSocket has already taken over S.socket, old completed caption must NOT be written back
    hostCaption = null;
    replayEvents.length = 0;
    const oldSock = { readyState: WebSocketMock.CLOSED };
    const newSock = { readyState: WebSocketMock.OPEN };
    S.socket = newSock;
    runRestore({
        _switchOldSocket: oldSock,
        previousReactSwitchSnapshot: { messages: [] },
        previousChatTurnState: completedSpokenSnap,
    });
    assert.equal(hostCaption, null, 'must NOT restore old completed caption after a new socket has taken over');
    assert.equal(replayEvents.length, 0);

    // 6) Fallback text strips [play_music:...] directives under captionOnly
    hostCaption = null;
    replayEvents.length = 0;
    assert.equal(
        pipeline.restoreSwitchSnapshot(
            {
                turnId: 'turn-spoken-music-tag',
                endSealed: true,
                spokenText: '来听歌吧[play_music:night-song] ',
                spokenSplit: true,
                fullText: '',
                compactCaption: null,
            },
            { captionOnly: true },
        ),
        true,
    );
    assert.ok(hostCaption && hostCaption.text === '来听歌吧' && hostCaption.lastSegmentText === '来听歌吧');
});

test('CodeRabbit R4 pc=4959435565: late continuation frames after game close are blocked by _revokedGameCaptionTurnIds while new turns recover', () => {
    const h = createPipelineHarness({ mergeMessages: false });
    const pipeline = h.window.AssistantTurnPipeline;
    let hostCaption = null;
    const hostCaptionWrites = [];
    const captionEvents = [];

    h.window.reactChatWindowHost = Object.assign({}, h.window.reactChatWindowHost || {}, {
        getCompactCaption: () => hostCaption,
        setCompactCaption: (cap) => {
            hostCaption = cap;
            hostCaptionWrites.push(cap);
        },
    });
    h.window.addEventListener('neko-compact-caption-update', (ev) => {
        if (ev && ev.detail) captionEvents.push(ev.detail);
    });

    // 1) Game mirror turn starts and publishes live compact caption
    h.window.appState.assistantTurnId = 'turn-game-late-frame';
    h.window.dispatchEvent({
        type: 'neko-game-window-state-change',
        detail: { action: 'opened', sessionId: 'sess-late-frame', gameType: 'soccer' },
    });
    h.window.dispatchEvent({
        type: 'neko-assistant-turn-start',
        detail: {
            turnId: 'turn-game-late-frame',
            meta: { source: 'game_route', mirror: { session_id: 'sess-late-frame' } },
        },
    });
    pipeline.beginTurn({ turnId: 'turn-game-late-frame' });
    h.window.appendMessage('开局第一句。', 'assistant', true, {
        turn_id: 'turn-game-late-frame',
        ui_enabled: false,
        tts_enabled: true,
    });
    assert.ok(hostCaption && hostCaption.turnId === 'turn-game-late-frame');
    assert.equal(captionEvents.length, 1);

    // 2) User closes the game window (host clears caption, adapter records turn in _revokedGameCaptionTurnIds)
    h.window.dispatchEvent({
        type: 'neko-game-window-state-change',
        detail: { action: 'closed', sessionId: 'sess-late-frame', gameType: 'soccer' },
    });
    hostCaption = null;
    hostCaptionWrites.length = 0;
    captionEvents.length = 0;

    // 3) Late isNewMessage=false continuation frames (spoken-only and visible-text) MUST NOT write back to host
    h.window.appendMessage('迟到的口播续帧。', 'assistant', false, {
        turn_id: 'turn-game-late-frame',
        ui_enabled: false,
        tts_enabled: true,
    });
    h.window.appendMessage('迟到的正文续帧。', 'assistant', false, {
        turn_id: 'turn-game-late-frame',
        ui_enabled: true,
        tts_enabled: true,
    });
    assert.equal(hostCaption, null, 'late continuation frame after game close must NOT repopulate host caption');
    assert.equal(hostCaptionWrites.length, 0, 'late continuation frame must NOT call host.setCompactCaption');
    assert.equal(captionEvents.length, 0, 'late continuation frame must NOT dispatch neko-compact-caption-update');
    const postCloseSnap = pipeline.captureSwitchSnapshot();
    assert.equal(postCloseSnap.captionRevokedByGameClose, true);
    assert.equal(postCloseSnap.compactCaption, null);

    // 3b) Real WebSocket assistant_response entry path (CodeRabbit rev=6388212735 Nitpick):
    //     closing game A and then feeding renderable frames with game A mirror metadata
    //     through the real app-websocket.js assistant_response handler (which triggers
    //     ensureAssistantTurnStarted -> neko-assistant-turn-start) MUST NOT clear
    //     _revokedGameCaptionTurnIds or write back host caption.
    const wsStartFnAnchor = '    function ensureAssistantTurnStarted(source, serverTurnId, responseMeta, requestId) {';
    const wsStartFnEndAnchor = '    function emitAssistantSpeechCancel(source) {';
    const wsStartFnStart = APP_WEBSOCKET_SOURCE.indexOf(wsStartFnAnchor);
    const wsStartFnEnd = APP_WEBSOCKET_SOURCE.indexOf(wsStartFnEndAnchor, wsStartFnStart);
    assert.ok(wsStartFnStart >= 0 && wsStartFnEnd > wsStartFnStart, 'failed to slice ensureAssistantTurnStarted');
    const wsStartFnSlice = APP_WEBSOCKET_SOURCE.slice(wsStartFnStart, wsStartFnEnd);

    const wsAssistantResponseSlice = handlerBody(APP_WEBSOCKET_SOURCE, 'assistant_response');

    const turnStartEvents = [];
    h.window.addEventListener('neko-assistant-turn-start', (ev) => {
        if (ev && ev.detail) turnStartEvents.push(ev.detail);
    });
    let localTurnSeq = 0;
    const wsRunner = vm.runInNewContext(
        `(function () {
            function normalizeAssistantTurnId(id) {
                return id ? String(id).trim() : null;
            }
            function allocateAssistantTurnId(id) {
                return normalizeAssistantTurnId(id) || ('turn-local-' + (++localTurnSeq));
            }
            function resolveAssistantRequestId(reqId, meta) {
                return reqId || (meta && meta.request_id) || null;
            }
            function getRenderableAssistantChunkText(text) {
                return typeof text === 'string' ? text.trim() : '';
            }
            function isVisitAssistantMirrorResponse() { return false; }
            function clearPendingAssistantTurnStart() {
                S.assistantPendingTurnServerId = null;
                S.assistantTurnAwaitingBubble = false;
            }
            function logAssistantLifecycle() {}
            function emitAssistantLifecycleEvent(name, detail) {
                window.dispatchEvent({ type: name, detail: detail });
            }
            ${wsStartFnSlice}
            function handleAssistantResponseFrame(response) {
                ${wsAssistantResponseSlice}
            }
            return { handleAssistantResponseFrame: handleAssistantResponseFrame };
        })()`,
        {
            window: h.window,
            S: h.window.appState,
            console: { log() {}, warn() {} },
            Date,
            Array,
            String,
            localTurnSeq,
        },
    );

    // Same revoked turn_id via real WS handler (isNewMessage=true -> fires neko-assistant-turn-start)
    // Uses actual badminton mirror source 'game-llm-result' + mirror.session_id (without game_route)
    wsRunner.handleAssistantResponseFrame({
        type: 'assistant_response',
        isNewMessage: true,
        turn_id: 'turn-game-late-frame',
        text: '关闭后通过真实 WS 入口到达的同轮游戏帧。',
        metadata: { source: 'game-llm-result', mirror: { session_id: 'sess-late-frame' } },
    });
    // Brand-new turn_id for the same closed game A via game_route.session_id shape
    wsRunner.handleAssistantResponseFrame({
        type: 'assistant_response',
        isNewMessage: true,
        turn_id: 'turn-game-late-frame-2',
        text: '关闭后通过真实 WS 入口到达的另一轮已关游戏帧。',
        metadata: { source: 'game_route', game_route: { session_id: 'sess-late-frame', game_type: 'soccer' } },
    });
    assert.equal(turnStartEvents.length, 2, 'real WS entry must dispatch neko-assistant-turn-start for both frames');
    assert.equal(hostCaption, null, 'late closed-game frame via real WS entry must NOT write back host caption');
    assert.equal(hostCaptionWrites.length, 0, 'late closed-game frame via real WS entry must NOT call host.setCompactCaption');
    assert.equal(captionEvents.length, 0, 'late closed-game frame via real WS entry must NOT emit compact caption event');

    // 4) Subsequent normal new turn via the SAME real WS entry clears revocation and writes host caption normally
    wsRunner.handleAssistantResponseFrame({
        type: 'assistant_response',
        isNewMessage: true,
        turn_id: 'turn-normal-after-late-frame',
        text: '正常新轮次字幕。',
        meta: { source: 'chat' },
    });
    assert.ok(hostCaption && hostCaption.turnId === 'turn-normal-after-late-frame');
    assert.equal(hostCaption.text, '正常新轮次字幕。');
    assert.equal(captionEvents.length, 1);
});

test('CodeRabbit rev=6388212735 Arch Finding: retired old WS dropping turn_end prevents rollback from resurrecting unsealed active turn', () => {
    const onMsgStartAnchor = 'return function dispatchMessage(event, _thisSocket) {';
    const onMsgEndAnchor = '        // Binary audio data';
    const onMsgStart = APP_WEBSOCKET_SOURCE.indexOf(onMsgStartAnchor);
    const onMsgEnd = APP_WEBSOCKET_SOURCE.indexOf(onMsgEndAnchor, onMsgStart);
    assert.ok(onMsgStart >= 0 && onMsgEnd > onMsgStart, 'failed to slice retired-socket guard from app-websocket.js');
    const onMsgGuardSlice = APP_WEBSOCKET_SOURCE.slice(onMsgStart + onMsgStartAnchor.length, onMsgEnd);

    const fnStartAnchor = '        const restorePreviousChatUi = () => {';
    const fnEndAnchor = '        // try 体里 line 486';
    const fnStart = APP_CHARACTER_SOURCE.indexOf(fnStartAnchor);
    const fnEnd = APP_CHARACTER_SOURCE.indexOf(fnEndAnchor, fnStart);
    assert.ok(fnStart >= 0 && fnEnd > fnStart, 'failed to slice restorePreviousChatUi from app-character.js');
    const restoreFnSlice = APP_CHARACTER_SOURCE.slice(fnStart, fnEnd);

    const h = createPipelineHarness({ mergeMessages: false });
    const S = h.window.appState;
    const WebSocketMock = { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 };

    function attachRealRetiredGuard(socket) {
        S.socket = socket;
        vm.runInNewContext(
            `(function () {
                var _thisSocket = S.socket;
                S.socket.onmessage = function (event) { ${onMsgGuardSlice}
                };
            })()`,
            {
                window: h.window,
                S,
                Blob: class FakeBlob {},
                JSON,
                Number,
                console: { log() {}, warn() {} },
            },
        );
    }

    function runPostClearRollback(oldSocket, previousChatTurnState) {
        const hostRestoreCalls = [];
        let pipelineRestoreCalls = 0;
        const origRestore = h.window.AssistantTurnPipeline.restoreSwitchSnapshot;
        h.window.AssistantTurnPipeline.restoreSwitchSnapshot = (snap, opts) => {
            pipelineRestoreCalls += 1;
            return origRestore(snap, opts);
        };
        h.window.reactChatWindowHost = {
            restoreSwitchSnapshot(snap, opts) {
                hostRestoreCalls.push({ snap, opts });
            },
        };
        try {
            vm.runInNewContext(
                `(function () {
                    var switchHasCommitted = false;
                    var _switchOldSocket = oldSocket;
                    var chatUiClearedForSwitch = true;
                    var previousDocumentTitle = 'Old Title';
                    var previousReactSwitchSnapshot = { messages: [{ id: 'm1', role: 'assistant', status: 'sent' }] };
                    var previousReactMessages = null;
                    var previousChatTurnState = snap;
                    var previousAssistantTurnLifecycle = null;
                    ${restoreFnSlice}
                    restorePreviousChatUi();
                })()`,
                {
                    window: h.window,
                    document: { title: 'New Title' },
                    console: { warn() {} },
                    S,
                    WebSocket: WebSocketMock,
                    String,
                    Array,
                    Set,
                    oldSocket,
                    snap: previousChatTurnState,
                },
            );
        } finally {
            h.window.AssistantTurnPipeline.restoreSwitchSnapshot = origRestore;
        }
        return { hostRestoreCalls, pipelineRestoreCalls };
    }

    // 1) All server turn-termination frames dropped while old WS is retired (S.socket === null)
    //    must prevent rollback from resurrecting unsealed active turn IDs or unended lifecycle.
    const terminalPayloads = [
        { type: 'system', data: 'turn end' },
        { type: 'system', data: 'turn end agent_callback' },
        { type: 'response_discarded', will_retry: false, reason: 'safety' },
        { type: 'session_ended_by_server', input_mode: 'text' },
        { type: 'user_activity', interrupted_speech_id: 'sp-1' },
    ];
    for (const payload of terminalPayloads) {
        const oldSock = { readyState: WebSocketMock.OPEN };
        attachRealRetiredGuard(oldSock);
        // Simulate switch retiring old socket (app-character.js L1606)
        oldSock._nekoDroppedTurnTerminal = false;
        S.socket = null;
        S.assistantTurnId = null;
        S.assistantPendingTurnServerId = null;
        S.assistantTurnAwaitingBubble = false;
        S.assistantTurnCompletedId = null;
        S.assistantTurnSettledId = null;
        h.window.AssistantTurnPipeline.reset('character-switch');

        // Server delivers terminal frame while S.socket === null
        oldSock.onmessage({ data: JSON.stringify(payload) });
        assert.equal(
            oldSock._nekoDroppedTurnTerminal,
            true,
            `retired socket must record dropped terminal frame: ${JSON.stringify(payload)}`,
        );

        const res = runPostClearRollback(oldSock, {
            turnId: 'turn-retired-unsealed',
            endSealed: false,
            assistantTurnId: 'turn-retired-unsealed',
            assistantPendingTurnServerId: 'srv-retired',
            assistantTurnAwaitingBubble: true,
        });
        assert.equal(res.hostRestoreCalls.length, 1, 'chat history messages must still restore');
        assert.deepEqual(
            { ...res.hostRestoreCalls[0].opts },
            { rescheduleGalgame: false, restoreTurnLifecycle: false },
            `dropped ${payload.type} must block unended turnLifecycle restore & GalGame reschedule`,
        );
        assert.equal(res.pipelineRestoreCalls, 0, `dropped ${payload.type} must not resurrect unsealed pipeline state`);
        assert.equal(S.assistantTurnId, null, 'S.assistantTurnId must stay null after dropped terminal frame');
        assert.equal(S.assistantTurnAwaitingBubble, false, 'S.assistantTurnAwaitingBubble must stay false');
        assert.equal(h.window.AssistantTurnPipeline.isInFlight(), false, 'pipeline must stay idle');
    }

    // 2) Control: non-terminal frames (response_discarded with will_retry=true, pong) while retired
    //    keep _nekoDroppedTurnTerminal=false so genuinely in-flight unsealed turns still restore.
    const controlSock = { readyState: WebSocketMock.OPEN };
    attachRealRetiredGuard(controlSock);
    controlSock._nekoDroppedTurnTerminal = false;
    S.socket = null;
    S.assistantTurnId = null;
    S.assistantTurnCompletedId = null;
    S.assistantTurnSettledId = null;
    h.window.AssistantTurnPipeline.reset('character-switch');
    controlSock.onmessage({ data: JSON.stringify({ type: 'pong' }) });
    controlSock.onmessage({ data: JSON.stringify({ type: 'response_discarded', will_retry: true }) });
    assert.equal(controlSock._nekoDroppedTurnTerminal, false);
    const controlRes = runPostClearRollback(controlSock, {
        turnId: 'turn-still-live',
        endSealed: false,
        assistantTurnId: 'turn-still-live',
    });
    assert.deepEqual({ ...controlRes.hostRestoreCalls[0].opts }, {
        rescheduleGalgame: false,
        restoreTurnLifecycle: true,
    });
    assert.equal(controlRes.pipelineRestoreCalls, 1);
    assert.equal(S.assistantTurnId, 'turn-still-live');

    // 3) Post-clear rollback of an unsealed snapshot whose turn is already marked completed/settled
    //    in appState must also refuse to resurrect active turn state.
    const completedSock = { readyState: WebSocketMock.OPEN, _nekoDroppedTurnTerminal: false };
    S.socket = null;
    S.assistantTurnId = null;
    S.assistantTurnCompletedId = 'turn-already-done';
    S.assistantTurnSettledId = null;
    h.window.AssistantTurnPipeline.reset('character-switch');
    const completedRes = runPostClearRollback(completedSock, {
        turnId: 'turn-already-done',
        endSealed: false,
        assistantTurnId: 'turn-already-done',
    });
    assert.deepEqual({ ...completedRes.hostRestoreCalls[0].opts }, {
        rescheduleGalgame: false,
        restoreTurnLifecycle: false,
    });
    assert.equal(completedRes.pipelineRestoreCalls, 0);
    assert.equal(S.assistantTurnId, null);

    // 4) Fallback previousReactMessages branch in app-character.js (when host lacks restoreSwitchSnapshot)
    //    must also settle orphaned streaming assistant bubbles to 'sent' when !canRestoreActiveTurn.
    const fallbackMsgs = [];
    h.window.reactChatWindowHost = {
        getState: () => ({ messages: [] }),
        setMessages: (msgs) => { fallbackMsgs.push(...msgs); },
    };
    const fallbackSock = { readyState: WebSocketMock.OPEN, _nekoDroppedTurnTerminal: true };
    S.socket = null;
    S.assistantTurnId = null;
    S.assistantTurnCompletedId = null;
    S.assistantTurnSettledId = null;
    h.window.AssistantTurnPipeline.reset('character-switch');
    vm.runInNewContext(
        `(function () {
            var switchHasCommitted = false;
            var _switchOldSocket = fallbackSock;
            var chatUiClearedForSwitch = true;
            var previousDocumentTitle = 'Old Title';
            var previousReactSwitchSnapshot = null;
            var previousReactMessages = [
                { id: 'm-fb-1', role: 'assistant', status: 'streaming', blocks: [{ type: 'text', text: '半截回复' }] },
                { id: 'm-fb-2', role: 'user', status: 'sent', blocks: [{ type: 'text', text: '你好' }] }
            ];
            var previousChatTurnState = { turnId: 'turn-fb', endSealed: false, assistantTurnId: 'turn-fb' };
            var previousAssistantTurnLifecycle = null;
            ${restoreFnSlice}
            restorePreviousChatUi();
        })()`,
        {
            window: h.window,
            document: { title: 'New Title' },
            console: { warn() {} },
            S,
            WebSocket: WebSocketMock,
            Object,
            String,
            Array,
            Set,
            fallbackSock,
        },
    );
    assert.equal(fallbackMsgs.length, 2);
    assert.equal(fallbackMsgs[0].status, 'sent', 'fallback rollback without active turn must settle streaming assistant bubble');
    assert.equal(fallbackMsgs[1].status, 'sent');

    // 5) Fallback previousReactMessages branch with ONLY a failed local user bubble when canRestoreActiveTurn=true
    //    must preserve both the failed user bubble and the still-streaming assistant bubble.
    const fallbackLiveMsgs = [];
    h.window.reactChatWindowHost = {
        getState: () => ({
            messages: [
                { id: 'm-fb-failed-user', role: 'user', status: 'failed', blocks: [{ type: 'text', text: '发送失败' }] },
            ],
        }),
        setMessages: (msgs) => { fallbackLiveMsgs.push(...msgs); },
    };
    const fallbackLiveSock = { readyState: WebSocketMock.OPEN, _nekoDroppedTurnTerminal: false };
    S.socket = null;
    S.assistantTurnId = null;
    S.assistantTurnCompletedId = null;
    S.assistantTurnSettledId = null;
    h.window.AssistantTurnPipeline.reset('character-switch');
    vm.runInNewContext(
        `(function () {
            var switchHasCommitted = false;
            var _switchOldSocket = fallbackLiveSock;
            var chatUiClearedForSwitch = true;
            var previousDocumentTitle = 'Old Title';
            var previousReactSwitchSnapshot = null;
            var previousReactMessages = [
                { id: 'm-fb-stream', role: 'assistant', status: 'streaming', blocks: [{ type: 'text', text: '继续流式输出' }] }
            ];
            var previousChatTurnState = { turnId: 'turn-fb-live', endSealed: false, assistantTurnId: 'turn-fb-live' };
            var previousAssistantTurnLifecycle = null;
            ${restoreFnSlice}
            restorePreviousChatUi();
        })()`,
        {
            window: h.window,
            document: { title: 'New Title' },
            console: { warn() {} },
            S,
            WebSocket: WebSocketMock,
            Object,
            String,
            Array,
            Set,
            fallbackLiveSock,
        },
    );
    assert.equal(fallbackLiveMsgs.length, 2);
    assert.equal(fallbackLiveMsgs[0].status, 'streaming', 'failed local user bubble must not settle restorable streaming bubble in fallback branch');
    assert.equal(fallbackLiveMsgs[1].status, 'failed');
});

test('CodeRabbit Minor pc=4960427571: pre-retirement response_discarded(!will_retry) during config await blocks rollback resurrection in both early and post-clear paths', () => {
    const discardAnchor = '            if (!response.will_retry) {';
    const discardEndAnchor = '            window.assistantReplyCurrentTurnId = null;';
    const discardStart = APP_WEBSOCKET_SOURCE.indexOf(discardAnchor);
    const discardEnd = APP_WEBSOCKET_SOURCE.indexOf(discardEndAnchor, discardStart);
    assert.ok(discardStart >= 0 && discardEnd > discardStart, 'failed to slice live response_discarded handler');
    const discardSlice = APP_WEBSOCKET_SOURCE.slice(discardStart, discardEnd + discardEndAnchor.length);

    const fnStartAnchor = '        const restorePreviousChatUi = () => {';
    const fnEndAnchor = '        // try 体里 line 486';
    const fnStart = APP_CHARACTER_SOURCE.indexOf(fnStartAnchor);
    const fnEnd = APP_CHARACTER_SOURCE.indexOf(fnEndAnchor, fnStart);
    assert.ok(fnStart >= 0 && fnEnd > fnStart);
    const restoreFnSlice = APP_CHARACTER_SOURCE.slice(fnStart, fnEnd);

    const backfillAnchor = '            if (previousChatTurnState && typeof previousChatTurnState === \'object\' && previousAssistantTurnLifecycle) {';
    const backfillEndAnchor = '            chatUiClearedForSwitch = true;';
    const backfillStart = APP_CHARACTER_SOURCE.indexOf(backfillAnchor);
    const backfillEnd = APP_CHARACTER_SOURCE.indexOf(backfillEndAnchor, backfillStart);
    assert.ok(backfillStart >= 0 && backfillEnd > backfillStart, 'failed to slice snapshot backfill block');
    const backfillSlice = APP_CHARACTER_SOURCE.slice(backfillStart, backfillEnd);

    const WebSocketMock = { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 };

    function runLiveResponseDiscarded(h, S, sock, response) {
        vm.runInNewContext(
            `(function () {
                var _thisSocket = sock;
                function resolveAssistantRequestId(reqId) { return reqId || ''; }
                function emitAssistantSpeechCancel() { S.assistantSpeechActiveTurnId = null; }
                function clearPendingAssistantTurnStart() {
                    S.assistantPendingTurnServerId = null;
                    S.assistantTurnAwaitingBubble = false;
                    S.pendingTextTurnSubmitAt = 0;
                }
                function clearPendingPartialPolicyStatus() {}
                ${discardSlice}
            })()`,
            {
                S,
                sock,
                response,
                window: h.window,
                console: { log() {}, warn() {} },
                Date,
                String,
                CustomEvent: function CustomEvent(type, init) {
                    return { type, detail: init ? init.detail : null };
                },
            },
        );
    }

    function runRollbackScenario({ cleared, failOnPreRetireDiscard, willRetry, awaitingOnly }) {
        const h = createPipelineHarness({ mergeMessages: false });
        const S = h.window.appState;
        const oldSock = { readyState: WebSocketMock.OPEN, _nekoDroppedTurnTerminal: false };
        S.socket = oldSock;
        S.isSwitchingCatgirl = true;
        S.assistantTurnCompletedId = null;
        S.assistantTurnSettledId = null;

        const turnId = awaitingOnly ? null : 'turn-pre-retire-T';
        if (turnId) {
            h.window.AssistantTurnPipeline.beginTurn({ turnId });
            S.assistantTurnId = turnId;
        } else {
            S.assistantTurnId = null;
        }
        S.assistantPendingTurnServerId = 'srv-pre-retire-T';
        S.assistantTurnAwaitingBubble = Boolean(awaitingOnly);
        S.assistantTurnRequestId = 'req-pre-retire-T';

        // Step 1: switchCatgirl try entry captures lifecycle & runs emitAssistantSpeechCancel('character_switch')
        const previousAssistantTurnLifecycle = {
            assistantTurnId: S.assistantTurnId || null,
            assistantPendingTurnServerId: S.assistantPendingTurnServerId || null,
            assistantTurnAwaitingBubble: Boolean(S.assistantTurnAwaitingBubble),
            assistantTurnRequestId: S.assistantTurnRequestId || null,
        };
        S.assistantTurnId = null;
        S.assistantPendingTurnServerId = null;
        S.assistantTurnAwaitingBubble = false;
        S.assistantSpeechActiveTurnId = null;

        // Step 2: during await fetch('/api/characters'), old socket is still live (S.socket === oldSock)
        if (failOnPreRetireDiscard) {
            runLiveResponseDiscarded(h, S, oldSock, {
                type: 'response_discarded',
                reason: 'safety_reject',
                will_retry: Boolean(willRetry),
                request_id: 'req-pre-retire-T',
            });
        }

        let previousChatTurnState = null;
        if (cleared) {
            // Step 3: config succeeded -> retire socket (keeping _nekoDroppedTurnTerminal), capture & backfill, then clear
            S.socket = null;
            previousChatTurnState = h.window.AssistantTurnPipeline.captureSwitchSnapshot();
            vm.runInNewContext(
                `(function () {
                    var _switchOldSocket = oldSock;
                    ${backfillSlice}
                })()`,
                {
                    S,
                    oldSock,
                    previousChatTurnState,
                    previousAssistantTurnLifecycle,
                    String,
                    Boolean,
                },
            );
            h.window.AssistantTurnPipeline.reset('character-switch');
        }

        // Step 4: rollback runs (early if !cleared, post-clear if cleared)
        const hostRestoreCalls = [];
        h.window.reactChatWindowHost = {
            restoreSwitchSnapshot(snap, opts) {
                hostRestoreCalls.push({ snap, opts });
            },
        };
        vm.runInNewContext(
            `(function () {
                var switchHasCommitted = false;
                var _switchOldSocket = oldSock;
                var chatUiClearedForSwitch = isCleared;
                var previousDocumentTitle = 'Old Title';
                var previousReactSwitchSnapshot = { messages: [] };
                var previousReactMessages = null;
                ${restoreFnSlice}
                restorePreviousChatUi();
            })()`,
            {
                window: h.window,
                document: { title: 'New Title' },
                console: { warn() {} },
                S,
                WebSocket: WebSocketMock,
                String,
                Boolean,
                Array,
                Set,
                Object,
                oldSock,
                isCleared: cleared,
                previousChatTurnState,
                previousAssistantTurnLifecycle,
            },
        );
        return { S, oldSock, pipeline: h.window.AssistantTurnPipeline, previousChatTurnState, hostRestoreCalls };
    }

    // Case 1: Early failure (config fetch fails) after pre-retirement terminal response_discarded -> must NOT restore turn T
    const earlyDiscarded = runRollbackScenario({ cleared: false, failOnPreRetireDiscard: true, willRetry: false, awaitingOnly: false });
    assert.equal(earlyDiscarded.S.assistantTurnSettledId, 'turn-pre-retire-T');
    assert.equal(earlyDiscarded.oldSock._nekoDroppedTurnTerminal, true);
    assert.equal(earlyDiscarded.S.assistantTurnId, null, 'early rollback must NOT resurrect discarded turnId');
    assert.equal(earlyDiscarded.S.assistantPendingTurnServerId, null);
    assert.equal(earlyDiscarded.S.assistantTurnAwaitingBubble, false);

    // Case 2: Post-clear failure (clearAudioQueue fails) after pre-retirement terminal response_discarded -> backfill & rollback must NOT resurrect T
    const postClearDiscarded = runRollbackScenario({ cleared: true, failOnPreRetireDiscard: true, willRetry: false, awaitingOnly: false });
    assert.equal(postClearDiscarded.previousChatTurnState.assistantTurnId, null, 'backfill must NOT write back discarded turnId');
    assert.equal(postClearDiscarded.S.assistantTurnId, null, 'post-clear rollback must NOT resurrect discarded turnId');
    assert.equal(postClearDiscarded.pipeline.getSnapshot().turnId, null);
    assert.equal(postClearDiscarded.pipeline.isInFlight(), false);

    // Case 3: Awaiting-bubble-only turn (no turnId yet) cancelled by pre-retirement response_discarded -> early & post-clear must NOT restore awaiting flag
    const earlyAwaiting = runRollbackScenario({ cleared: false, failOnPreRetireDiscard: true, willRetry: false, awaitingOnly: true });
    assert.equal(earlyAwaiting.S.assistantTurnAwaitingBubble, false, 'early rollback must NOT restore cancelled awaitingBubble');
    assert.equal(earlyAwaiting.S.assistantPendingTurnServerId, null);
    const postClearAwaiting = runRollbackScenario({ cleared: true, failOnPreRetireDiscard: true, willRetry: false, awaitingOnly: true });
    assert.equal(postClearAwaiting.previousChatTurnState.assistantTurnAwaitingBubble, false, 'backfill must NOT write back cancelled awaitingBubble');
    assert.equal(postClearAwaiting.previousChatTurnState.assistantPendingTurnServerId, null, 'backfill must NOT write back cancelled pending server ID');
    assert.equal(postClearAwaiting.S.assistantTurnAwaitingBubble, false, 'post-clear rollback must NOT restore cancelled awaitingBubble');
    assert.equal(postClearAwaiting.S.assistantPendingTurnServerId, null);

    // Case 4 (Control): NO terminal frame during config await -> early & post-clear rollback STILL restore turn T!
    const earlyControl = runRollbackScenario({ cleared: false, failOnPreRetireDiscard: false, willRetry: false, awaitingOnly: false });
    assert.equal(earlyControl.S.assistantTurnId, 'turn-pre-retire-T', 'early rollback without terminal event must still restore active turn');
    assert.equal(earlyControl.S.assistantPendingTurnServerId, 'srv-pre-retire-T');
    const postClearControl = runRollbackScenario({ cleared: true, failOnPreRetireDiscard: false, willRetry: false, awaitingOnly: false });
    assert.equal(postClearControl.S.assistantTurnId, 'turn-pre-retire-T', 'post-clear rollback without terminal event must still restore active turn');
    assert.equal(postClearControl.pipeline.getSnapshot().turnId, 'turn-pre-retire-T');

    // Case 5 (Control): Retryable response_discarded (will_retry=true) must NOT set settled/terminal flags
    const retryControl = runRollbackScenario({ cleared: false, failOnPreRetireDiscard: true, willRetry: true, awaitingOnly: false });
    assert.equal(retryControl.oldSock._nekoDroppedTurnTerminal, false);
    assert.equal(retryControl.S.assistantTurnSettledId, null);
    assert.equal(retryControl.S.assistantTurnId, 'turn-pre-retire-T');
});

test('CodeRabbit Minor pc=4960427600: retired WS game_window_state_change closed revokes closed game caption on rollback without leaking to new session', () => {
    const onMsgStartAnchor = 'return function dispatchMessage(event, _thisSocket) {';
    const onMsgEndAnchor = '        // Binary audio data';
    const onMsgStart = APP_WEBSOCKET_SOURCE.indexOf(onMsgStartAnchor);
    const onMsgEnd = APP_WEBSOCKET_SOURCE.indexOf(onMsgEndAnchor, onMsgStart);
    assert.ok(onMsgStart >= 0 && onMsgEnd > onMsgStart);
    const onMsgGuardSlice = APP_WEBSOCKET_SOURCE.slice(onMsgStart + onMsgStartAnchor.length, onMsgEnd);

    const fnStartAnchor = '        const restorePreviousChatUi = () => {';
    const fnEndAnchor = '        // try 体里 line 486';
    const fnStart = APP_CHARACTER_SOURCE.indexOf(fnStartAnchor);
    const fnEnd = APP_CHARACTER_SOURCE.indexOf(fnEndAnchor, fnStart);
    assert.ok(fnStart >= 0 && fnEnd > fnStart);
    const restoreFnSlice = APP_CHARACTER_SOURCE.slice(fnStart, fnEnd);

    const WebSocketMock = { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 };

    const h = createPipelineHarness({ mergeMessages: false });
    const S = h.window.appState;
    const hostCaptionWrites = [];
    const gameWindowDispatches = [];
    h.window.addEventListener('neko-game-window-state-change', (ev) => {
        gameWindowDispatches.push(ev.detail);
    });
    h.window.reactChatWindowHost = {
        getCompactCaption: () => ({
            turnId: 'turn-game-A',
            segmentId: 'turn-game-A:s1',
            text: '游戏 A 的赛后字幕。',
            lastSegmentText: '游戏 A 的赛后字幕。',
            segments: [{ segmentId: 'turn-game-A:s1', text: '游戏 A 的赛后字幕。' }],
            isEnded: true,
            isTurnEnded: true,
        }),
        getCompactCaptionGameSessionId: () => 'sess-game-A',
        setCompactCaption(cap) {
            hostCaptionWrites.push(cap);
        },
        restoreSwitchSnapshot() {},
    };

    const oldSock = { readyState: WebSocketMock.OPEN };
    S.socket = oldSock;
    vm.runInNewContext(
        `(function () {
            var _thisSocket = S.socket;
            S.socket.onmessage = function (event) { ${onMsgGuardSlice}
            };
        })()`,
        {
            window: h.window,
            S,
            Blob: class FakeBlob {},
            JSON,
            Number,
            Object,
            String,
            console: { log() {}, warn() {} },
        },
    );

    // Capture completed game-A caption snapshot, then retire oldSock & clear pipeline
    h.window.dispatchEvent({
        type: 'neko-assistant-turn-start',
        detail: { turnId: 'turn-game-A', meta: { source: 'game_route', game_route: { session_id: 'sess-game-A', game_type: 'soccer' } } },
    });
    h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-game-A' });
    h.window.AssistantTurnPipeline.sealTurnEnd('turn-game-A');
    const gameSnap = h.window.AssistantTurnPipeline.captureSwitchSnapshot();
    assert.equal(gameSnap.captionGameSessionId, 'sess-game-A');
    S.socket = null;
    h.window.AssistantTurnPipeline.reset('character-switch');
    hostCaptionWrites.length = 0;

    // While oldSock is retired, backend pushes game_window_state_change: closed for game A
    oldSock.onmessage({
        data: JSON.stringify({
            type: 'game_window_state_change',
            action: 'closed',
            session_id: 'sess-game-A',
            game_type: 'soccer',
        }),
    });
    assert.equal(gameWindowDispatches.length, 0, 'retired old WS must NEVER dispatch game_window_state_change to window');
    assert.equal(oldSock._nekoDroppedClosedGameSessionIds['sess-game-A'], true);

    // Control 1: If a NEW socket already took over (S.socket === newSock), rollback helper must NOT leak old socket's closed-game record
    const newSock = { readyState: WebSocketMock.OPEN };
    S.socket = newSock;
    vm.runInNewContext(
        `(function () {
            var switchHasCommitted = false;
            var _switchOldSocket = oldSock;
            var chatUiClearedForSwitch = true;
            var previousDocumentTitle = 'Old Title';
            var previousReactSwitchSnapshot = { messages: [] };
            var previousReactMessages = null;
            var previousChatTurnState = gameSnap;
            var previousAssistantTurnLifecycle = null;
            ${restoreFnSlice}
            restorePreviousChatUi();
        })()`,
        {
            window: h.window,
            document: { title: 'New Title' },
            console: { warn() {} },
            S,
            WebSocket: WebSocketMock,
            Object,
            String,
            Array,
            Set,
            oldSock,
            gameSnap,
        },
    );
    // Verify new session was NOT poisoned by oldSock's closed-game record: a turn for sess-game-A on new session is still unrevoked
    const checkBeforeOwnRollback = h.window.AssistantTurnPipeline.restoreSwitchSnapshot(gameSnap, { captionOnly: true });
    assert.equal(checkBeforeOwnRollback, true, 'when a new socket took over, old socket closed-game record must NOT be applied');
    assert.equal(hostCaptionWrites.length, 1);

    // Now test the actual rollback path (S.socket === null -> noNewSocketTookOver === true)
    h.window.AssistantTurnPipeline.reset('character-switch');
    hostCaptionWrites.length = 0;
    const restoredHistoryCalls = [];
    h.window.reactChatWindowHost.restoreSwitchSnapshot = (snap, opts) => {
        restoredHistoryCalls.push({ snap, opts });
    };
    S.socket = null;
    vm.runInNewContext(
        `(function () {
            var switchHasCommitted = false;
            var _switchOldSocket = oldSock;
            var chatUiClearedForSwitch = true;
            var previousDocumentTitle = 'Old Title';
            var previousReactSwitchSnapshot = { messages: [{ id: 'm1', role: 'assistant', status: 'sent' }] };
            var previousReactMessages = null;
            var previousChatTurnState = gameSnap;
            var previousAssistantTurnLifecycle = null;
            ${restoreFnSlice}
            restorePreviousChatUi();
        })()`,
        {
            window: h.window,
            document: { title: 'New Title' },
            console: { warn() {} },
            S,
            WebSocket: WebSocketMock,
            Object,
            String,
            Array,
            Set,
            oldSock,
            gameSnap,
        },
    );
    assert.equal(restoredHistoryCalls.length, 1, 'chat history must still restore on rollback');
    assert.equal(hostCaptionWrites.length, 0, 'closed game caption must NOT be written back to host after retired WS dropped closed frame');

    // Control 2: If retired socket subsequently sees 'opened' for the same sessionId, it clears the dropped-closed entry
    oldSock.onmessage({
        data: JSON.stringify({
            type: 'game_window_state_change',
            action: 'opened',
            session_id: 'sess-game-A',
            game_type: 'soccer',
        }),
    });
    assert.equal(oldSock._nekoDroppedClosedGameSessionIds['sess-game-A'], undefined);
});

// Code blocks and tables are for the open chat. The chat bar gets her words only (`text`); the bubble beside
// her head also needs to know where the blocks are (`parts`). Both can only be told while the line breaks are still there.
const captionOutline = (event) => Array.from(event.parts || []).map((part) => (part.held ? '?' : '') + (part.block || part.text.trim()).replace(/\s+/g, ' ')).filter(Boolean);

test('a caption leaves code blocks and tables out and says where they were, also when they are still arriving', () => {
    const h = createPipelineHarness();
    const pipeline = h.window.AssistantTurnPipeline;
    pipeline.beginTurn({ turnId: 'turn-parts' });
    const seen = [];
    const chunks = ['先装依赖。\n``', '`bash\nnpm', ' i\n```\n改 `app.ts`。\n| 名字 ', '| 价格 |\n|--', '-|---|\n| 苹果 | 3 |\n\n', '完了。'];
    chunks.forEach((text, i) => {
        h.window.appendMessage(text, 'assistant', i === 0, { turn_id: 'turn-parts' });
        const event = h.captionEvents.at(-1);
        seen.push([event.text, ...captionOutline(event)]);
    });
    assert.deepEqual(seen, [
        ['先装依赖。', '先装依赖。'],
        ['先装依赖。', '先装依赖。', 'code'],
        ['先装依赖。 改 app.ts。', '先装依赖。', 'code', '改 app.ts。', '?| 名字'],
        ['先装依赖。 改 app.ts。', '先装依赖。', 'code', '改 app.ts。', '?| 名字 | 价格 | |--'],
        ['先装依赖。 改 app.ts。', '先装依赖。', 'code', '改 app.ts。', 'table'],
        ['先装依赖。 改 app.ts。 完了。', '先装依赖。', 'code', '改 app.ts。', 'table', '完了。'],
    ]);
    // She reads the cells out: the bar waits there for that many characters. Code is not read.
    assert.deepEqual(JSON.parse(JSON.stringify(h.captionEvents.at(-1).pauses)), [{ at: '先装依赖。 改 app.ts。'.length, spoken: '名字 价格 苹果 3'.length }]);
});

test('a part of the reply that is only a table: the next one waits in the bar until she has read it, and only that one', () => {
    const h = createPipelineHarness();
    h.window.t = (key) => (key === 'chat.writtenInChat' ? '写在聊天里了' : key);
    const pipeline = h.window.AssistantTurnPipeline;
    const table = '| 甲 | 乙 |\n|---|---|\n一 | 二\n\n';      // 没写两头竖线的行也是表格
    const spoken = '甲 乙 一 二'.length;
    pipeline.beginTurn({ turnId: 'turn-table' });
    ['我查了一下。', table, table, '就这些。', '还有吗？'].forEach((text) => h.window.appendMessage(text, 'assistant', true, { turn_id: 'turn-table' }));
    const latest = new Map(h.captionEvents.map((event) => [event.segmentId, [event.text, JSON.parse(JSON.stringify(event.pauses))]]));
    const waits = [...latest.values()];
    assert.deepEqual(waits, [['我查了一下。', []], ['', []], ['', []], ['就这些。', [{ at: 0, spoken: spoken * 2 }]], ['还有吗？', []]]);
    // Nothing but a table: the sentence comes first, the waiting after it.
    pipeline.beginTurn({ turnId: 'turn-only-table' });
    h.window.appendMessage(table, 'assistant', true, { turn_id: 'turn-only-table' });
    pipeline.flushAndSealTurnEnd('turn-only-table');
    const last = h.captionEvents.at(-1);
    assert.deepEqual([last.text, JSON.parse(JSON.stringify(last.pauses))], ['写在聊天里了', [{ at: 6, spoken }]]);
});

test('the bar says where the code is only for a reply that turns out to have no words at all', () => {
    const h = createPipelineHarness();
    h.window.t = (key) => (key === 'chat.writtenInChat' ? '写在聊天里了' : key);
    const pipeline = h.window.AssistantTurnPipeline;
    const text = (part, isNew, turn) => { h.window.appendMessage(part, 'assistant', isNew, { turn_id: turn }); return h.captionEvents.at(-1).text; };
    const code = '```js\nconst a = 1;\n```\n';
    pipeline.beginTurn({ turnId: 'turn-code' });
    assert.equal(text(code, true, 'turn-code'), '');
    assert.deepEqual(captionOutline(h.captionEvents.at(-1)), ['code'], 'beside her head it is mentioned at once');
    assert.equal(h.captionEvents.at(-1).__syncedToStore, false);
    pipeline.flushAndSealTurnEnd('turn-code');
    assert.equal(h.captionEvents.at(-1).text, '写在聊天里了');
    // Nothing is written and then taken back when words follow the code.
    pipeline.beginTurn({ turnId: 'turn-code-first' });
    assert.equal(text(code, true, 'turn-code-first'), '');
    assert.equal(text('好了。', false, 'turn-code-first'), '好了。');
    let count = h.captionEvents.length;
    pipeline.flushAndSealTurnEnd('turn-code-first');
    assert.equal(h.captionEvents.length, count);
    // Nor for a later part of the turn that is only code.
    pipeline.beginTurn({ turnId: 'turn-words' });
    assert.equal(text('我查一下。', true, 'turn-words'), '我查一下。');
    assert.equal(text(code, true, 'turn-words'), '');
    count = h.captionEvents.length;
    pipeline.flushAndSealTurnEnd('turn-words');
    assert.equal(h.captionEvents.slice(count).filter((event) => event.text).length, 0);
});

test('what could still have become a table is decided when that part of the reply is over', () => {
    const h = createPipelineHarness();
    const pipeline = h.window.AssistantTurnPipeline;
    pipeline.beginTurn({ turnId: 'turn-bars' });
    h.window.appendMessage('两个都行。\n| 甲 | 乙 |', 'assistant', true, { turn_id: 'turn-bars' });
    assert.equal(h.captionEvents.at(-1).text, '两个都行。');
    h.window.appendMessage('再说一句。\n| 丙 | 丁 |', 'assistant', true, { turn_id: 'turn-bars' });
    assert.deepEqual(h.captionEvents.map((event) => event.text), ['两个都行。', '两个都行。 | 甲 | 乙 |', '再说一句。']);
    assert.notEqual(h.captionEvents.at(-1).segmentId, h.captionEvents.at(-2).segmentId);
    pipeline.flushAndSealTurnEnd('turn-bars');
    assert.equal(h.captionEvents.at(-1).text, '再说一句。 | 丙 | 丁 |');
    const count = h.captionEvents.length;
    pipeline.sealTurnEnd('turn-bars');
    assert.equal(h.captionEvents.length, count, 'once is enough');
});

test('a long reply that switches to a spoken summary inside a code block or a table: the summary is her words', () => {
    for (const [body, block] of [['```js\nconst a = 1;', 'code'], ['| 甲 | 乙 |\n|---|---|\n| 1 | 2，', 'table'], ['| 甲 | 乙，', ''],
        ['````md\n```js\nx\n```', 'code'], ['~~~\nconst a = 1;', 'code'], ['```js\nx\n```', 'code'], ['```js', 'code']]) {
        const h = createPipelineHarness();
        const pipeline = h.window.AssistantTurnPipeline;
        pipeline.beginTurn({ turnId: 'turn-cut' });
        h.window.appendMessage(`写好了。\n${body}`, 'assistant', true, { turn_id: 'turn-cut' });
        h.window.appendMessage('\nconst b = 2;\n', 'assistant', false, { turn_id: 'turn-cut', tts_enabled: false });
        h.window.appendMessage('它先算 a，', 'assistant', false, { turn_id: 'turn-cut', ui_enabled: false, tts_enabled: true, tts_cutover: true });
        h.window.appendMessage('再算 b。', 'assistant', false, { turn_id: 'turn-cut', ui_enabled: false, tts_enabled: true });
        const cut = block ? '' : ` ${body}`;
        assert.deepEqual(captionOutline(h.captionEvents.at(-1)), block ? ['写好了。', block, '它先算 a，再算 b。'] : [`写好了。${cut} 它先算 a，再算 b。`]);
        assert.equal(h.captionEvents.at(-1).text, `写好了。${cut} 它先算 a，再算 b。`);
    }
    // Cut on the very line that opens a block at the end of a sentence.
    const h = createPipelineHarness();
    h.window.AssistantTurnPipeline.beginTurn({ turnId: 'turn-cut-line' });
    h.window.appendMessage('代码如下：```js', 'assistant', true, { turn_id: 'turn-cut-line' });
    h.window.appendMessage('它先算 a。\n再算 b。', 'assistant', false, { turn_id: 'turn-cut-line', ui_enabled: false, tts_enabled: true, tts_cutover: true });
    assert.deepEqual(captionOutline(h.captionEvents.at(-1)), ['代码如下：', 'code', '它先算 a。 再算 b。']);
});

test('putting a reply back after a failed character switch brings no code back with it', () => {
    for (const withHost of [true, false]) {
        const h = createPipelineHarness();
        const pipeline = h.window.AssistantTurnPipeline;
        if (withHost) {
            let kept = null;
            h.host.setCompactCaption = (cap) => { kept = cap && { ...cap, segments: [{ segmentId: cap.segmentId, text: cap.text, pauses: cap.pauses }] }; };
            h.host.getCompactCaption = () => kept;
        }
        pipeline.beginTurn({ turnId: 'turn-back' });
        h.window.appendMessage('写好了。\n| 甲 | 乙 |\n|---|---|\n| 1 | 2 |\n\n```js\nconst a = 1;\n```\n', 'assistant', true, { turn_id: 'turn-back' });
        const before = h.captionEvents.at(-1);
        const snapshot = pipeline.captureSwitchSnapshot();
        pipeline.reset('character-switch');
        assert.equal(pipeline.restoreSwitchSnapshot(snapshot), true);
        assert.equal(h.captionEvents.at(-1).__replay, true);
        assert.equal(h.captionEvents.at(-1).text, '写好了。');
        assert.deepEqual(h.captionEvents.at(-1).pauses, before.pauses);
        assert.equal(before.pauses.length, 1);
        // A bare snapshot has only the reply's own text to go by.
        pipeline.reset('character-switch');
        assert.equal(pipeline.restoreSwitchSnapshot({ ...snapshot, compactCaption: null }), true);
        assert.equal(h.captionEvents.at(-1).text, '写好了。');
        // A reply that was over keeps its last line, also when that looks like the start of a table.
        pipeline.reset('character-switch');
        const bars = '两个都行。\n| 甲 | 乙 |';
        assert.equal(pipeline.restoreSwitchSnapshot({ ...snapshot, compactCaption: null, endSealed: true, fullText: bars, spokenText: bars }), true);
        assert.equal(h.captionEvents.at(-1).text, '两个都行。 | 甲 | 乙 |');
        // One that was nothing but code says where it is, as it did when it ended; one still going does not yet.
        h.window.t = (key) => (key === 'chat.writtenInChat' ? '写在聊天里了' : key);
        const code = '```js\nconst a = 1;\n```';
        for (const [extra, options, said] of [[{ endSealed: true }, undefined, true], [{ endSealed: true }, { captionOnly: true }, true], [{ endSealed: false }, undefined, false]]) {
            pipeline.reset('character-switch');
            h.window.appState.assistantTurnId = null;
            const count = h.captionEvents.length;
            pipeline.restoreSwitchSnapshot({ ...snapshot, compactCaption: null, fullText: code, spokenText: code, ...extra }, options);
            assert.equal(h.captionEvents.slice(count).some((event) => event.text === '写在聊天里了'), said, JSON.stringify([extra, options]));
        }
    }
});
