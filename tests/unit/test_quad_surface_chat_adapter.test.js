'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const vm = require('node:vm');

const ADAPTER_PATH = path.resolve(__dirname, '..', '..', 'static', 'app', 'app-chat-adapter.js');
const ADAPTER_SOURCE = flatDomainScript(ADAPTER_PATH);

function createAdapterHarness(options = {}) {
    const messages = [];
    const viewProps = {};
    const subtitleUpdates = [];
    const captionEvents = [];
    const openedPowerRefs = [];
    const listeners = {};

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
        setViewProps(next) {
            Object.assign(viewProps, next);
        },
        openWindow() {},
    };

    const windowObj = {
        location: { pathname: options.pathname || '/' },
        __NEKO_MULTI_WINDOW__: Boolean(options.multiWindow),
        mergeMessagesEnabled: options.mergeMessages !== false,
        appState: { mergeMessagesEnabled: options.mergeMessages !== false },
        appChat: {},
        appChatTextUtils: {
            looksLikeStructuredRichText: options.looksLikeStructuredRichText || (() => false),
            splitIntoSentences: options.splitIntoSentences || ((text) => ({ sentences: [text], rest: '' })),
        },
        reactChatWindowHost: options.hostReady === false ? null : host,
        AgentHUD: {
            openPowerWindow(ref) {
                openedPowerRefs.push(ref);
                return { closed: false };
            },
        },
        updateSubtitleStreamingText(text) {
            subtitleUpdates.push(text);
        },
        beginSubtitleTurn() {},
        addEventListener(name, fn) {
            listeners[name] = listeners[name] || [];
            listeners[name].push(fn);
        },
        dispatchEvent(evt) {
            if (evt && evt.type === 'neko-compact-caption-update') {
                captionEvents.push(evt.detail);
            }
        },
        t(key, fallback) {
            return typeof fallback === 'string' ? fallback : key;
        },
    };
    windowObj.window = windowObj;
    // Globals another script (e.g. the desktop shell preload) wrote before the adapter loaded.
    if (options.windowPreset) Object.assign(windowObj, options.windowPreset);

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
        console: { log() {}, warn() {}, error() {} },
        setTimeout: () => 1,
        clearTimeout: () => {},
        setInterval: () => 1,
        clearInterval: () => {},
        Date,
    };

    vm.runInNewContext(ADAPTER_SOURCE, context, { filename: 'app-chat-adapter.js' });
    return { window: windowObj, host, messages, viewProps, subtitleUpdates, captionEvents, openedPowerRefs };
}

function sampleOutcomeBlock(overrides = {}) {
    return Object.assign({
        type: 'task_outcome',
        commissionId: 'c_1',
        status: 'completed',
        title: 'Fix auth check',
        familiar: { title: 'Coder', preset: 'coder', level: 3 },
        highlights: ['Edited 2 files'],
        detailRef: { page: 'commission', commission: 'c_1', tab: 'overview' },
    }, overrides);
}

test('task_outcome stage + attach binds to matching turn bubble and survives merge streaming updates', () => {
    const h = createAdapterHarness({ mergeMessages: true });
    h.window._nekoAssistantTurnId = 't_1';

    assert.equal(h.window.stageReactTaskOutcome({
        type: 'task_outcome_stage',
        delivery_id: 'd_1',
        block: sampleOutcomeBlock(),
    }), true);

    h.window.appendMessage('First part. ', 'assistant', true);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].turnId, 't_1');

    assert.equal(h.window.commitReactTaskOutcome({
        type: 'task_outcome_commit',
        delivery_id: 'd_1',
        mode: 'attach',
        turn_id: 't_1',
    }), true);
    assert.equal(h.messages[0].blocks.length, 2);
    assert.equal(h.messages[0].blocks[1].type, 'task_outcome');

    // Streaming continuation must preserve the attached task_outcome block.
    h.window.appendMessage('Second part.', 'assistant', false);
    assert.equal(h.messages[0].blocks.length, 2);
    assert.equal(h.messages[0].blocks[0].text, 'First part. Second part.');
    assert.equal(h.messages[0].blocks[1].type, 'task_outcome');
});

test('task_outcome commit(attach) arriving before first bubble queues and attaches once bubble appears', () => {
    const h = createAdapterHarness({ mergeMessages: true });
    h.window.stageReactTaskOutcome({ delivery_id: 'd_early', block: sampleOutcomeBlock({ commissionId: 'c_early' }) });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_early',
        mode: 'attach',
        turn_id: 't_early',
    }), true);
    assert.equal(h.messages.length, 0);

    h.window._nekoAssistantTurnId = 't_early';
    h.window.appendMessage('All done!', 'assistant', true);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].blocks.length, 2);
    assert.equal(h.messages[0].blocks[1].commissionId, 'c_early');
});

test('task_outcome standalone uses fallback block when stage was missed, and withdraw only clears queue', () => {
    const h = createAdapterHarness();

    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_standalone',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_solo', status: 'failed' }),
    }), true);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].role, 'system');
    assert.equal(h.messages[0].blocks[0].commissionId, 'c_solo');

    h.window.stageReactTaskOutcome({
        delivery_id: 'd_drop',
        block: sampleOutcomeBlock({ commissionId: 'c_drop' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({ delivery_id: 'd_drop', mode: 'withdraw' }), true);
    // Subsequent attach without fallback block is a no-op because withdraw removed it.
    assert.equal(h.window.commitReactTaskOutcome({ delivery_id: 'd_drop', mode: 'attach', turn_id: 't_x' }), false);
    assert.equal(h.messages.length, 1);
});

test('gemini_response splits ui_enabled=false/tts_enabled=true into spokenStreamText without duplicating body', () => {
    const h = createAdapterHarness({ mergeMessages: true });
    h.window._nekoAssistantTurnId = 't_split';

    // 1. Normal opening piece
    h.window.appendMessage('Opening line.', 'assistant', true);
    assert.equal(h.subtitleUpdates.at(-1), 'Opening line.');
    assert.equal(h.captionEvents.at(-1).text, 'Opening line.');

    // 2. UI-only detail piece (tts_enabled: false): enters bubble, NOT subtitle or compact caption
    const subCountBefore = h.subtitleUpdates.length;
    const capCountBefore = h.captionEvents.length;
    h.window.appendMessage(' Long code details.', 'assistant', false, { tts_enabled: false });
    assert.equal(h.messages[0].blocks[0].text, 'Opening line. Long code details.');
    assert.equal(h.subtitleUpdates.length, subCountBefore);
    assert.equal(h.captionEvents.length, capCountBefore);

    // 3. Spoken-only summary piece (ui_enabled: false, tts_enabled: true): updates spokenStreamText & caption, not bubble body
    h.window.appendMessage('Here is the spoken summary.', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });
    assert.equal(h.messages[0].blocks[0].text, 'Opening line. Long code details.');
    assert.equal(h.messages[0].spokenStreamText, 'Opening line. Here is the spoken summary.');
    assert.equal(h.window.getAssistantTurnSpokenText(), 'Opening line. Here is the spoken summary.');
    assert.equal(h.window._assistantTurnSpokenSplit, true);
    assert.equal(h.subtitleUpdates.at(-1), 'Opening line. Here is the spoken summary.');
    assert.equal(h.captionEvents.at(-1).text, 'Opening line. Here is the spoken summary.');
});

test('legacy desktop shell names read and write the renamed assistant reply globals', () => {
    // An older desktop shell preload wrote the queue under the old name before the adapter loaded.
    const h = createAdapterHarness({
        mergeMessages: false,
        windowPreset: { _realisticGeminiQueue: ['加载前按旧名排队的句子。'], _realisticGeminiVersion: 4 },
    });
    const w = h.window;
    const pipeline = w.AssistantTurnPipeline;
    assert.deepEqual(Array.from(w._assistantReplyQueue), ['加载前按旧名排队的句子。']);
    assert.equal(w._assistantReplyVersion, 4);

    // Reads return the live array and the same bubble function, so in-place pushes stay visible.
    assert.equal(w._realisticGeminiQueue, w._assistantReplyQueue);
    w._assistantReplyQueue.push('后来按新名排队的句子。');
    assert.equal(w._realisticGeminiQueue.length, 2);
    assert.equal(typeof w.createGeminiBubble, 'function');
    assert.equal(w.createGeminiBubble, w.createAssistantBubble);

    const events = [];
    pipeline.subscribe((_snapshot, event) => events.push(event));
    w._nekoAssistantTurnId = 't_shell_flush';
    // Verbatim from the older shell's _flushRealisticQueue (chat-websocket-bridge.js).
    const queue = w._realisticGeminiQueue;
    for (let i = 0; i < queue.length; i++) w.createGeminiBubble(queue[i]);
    w._realisticGeminiQueue = [];
    w._realisticGeminiVersion = (w._realisticGeminiVersion || 0) + 1;
    w._isProcessingRealisticQueue = false;

    assert.deepEqual(h.messages.map((m) => m.blocks[0].text), ['加载前按旧名排队的句子。', '后来按新名排队的句子。']);
    assert.deepEqual(Array.from(w._assistantReplyQueue), []);
    assert.equal(w._realisticGeminiQueue, w._assistantReplyQueue);
    assert.equal(w._assistantReplyVersion, 5);
    assert.equal(w._realisticGeminiVersion, 5);
    assert.ok(events.some((e) => e.type === 'legacy-write' && e.field === '_assistantReplyQueue'));
    assert.ok(events.some((e) => e.type === 'legacy-write' && e.field === '_assistantReplyVersion'));
    const counts = pipeline.getLegacyGlobalWriteCounts();
    assert.equal(counts._assistantReplyQueue, 1);
    assert.equal(counts._assistantReplyVersion, 1);

    // Writing the old function name replaces the new one.
    const replacement = () => null;
    w.createGeminiBubble = replacement;
    assert.equal(w.createAssistantBubble, replacement);
    assert.equal(w.createGeminiBubble, replacement);
});

test('renderStructuredAssistantMessage preserves task_outcome blocks attached to earlier bubbles collapsed when merge is off', () => {
    const h = createAdapterHarness({
        mergeMessages: false,
        looksLikeStructuredRichText: (text) => typeof text === 'string' && text.includes('```'),
    });
    h.window._nekoAssistantTurnId = 't_collapse';

    // 1. First sentence bubble gets outcome c_early_1 attached.
    h.window.createAssistantBubble('First sentence.', { turnId: 't_collapse' });
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_c1',
        block: sampleOutcomeBlock({ commissionId: 'c_early_1' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_c1',
        mode: 'attach',
        turn_id: 't_collapse',
    }), true);

    // 2. Second sentence bubble gets outcome c_early_2 attached.
    h.window.createAssistantBubble('Second sentence.', { turnId: 't_collapse' });
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_c2',
        block: sampleOutcomeBlock({ commissionId: 'c_early_2' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_c2',
        mode: 'attach',
        turn_id: 't_collapse',
    }), true);

    // 3. Third sentence bubble (surviving bubble) gets outcome c_surviving attached.
    h.window.createAssistantBubble('Third sentence.', { turnId: 't_collapse' });
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_c3',
        block: sampleOutcomeBlock({ commissionId: 'c_surviving' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_c3',
        mode: 'attach',
        turn_id: 't_collapse',
    }), true);

    assert.equal(h.messages.length, 3);
    assert.equal(h.window.currentTurnAssistantBubbles.length, 3);

    // 4. Structured markdown chunk triggers renderStructuredAssistantMessage, collapsing bubbles 1 & 2 into bubble 3.
    h.window._assistantTurnFullText = 'First sentence. Second sentence. Third sentence.';
    h.window.appendMessage('\n```js\nconsole.log(1);\n```', 'assistant', false);

    assert.equal(h.messages.length, 1);
    const outcomeIds = Array.from(h.messages[0].blocks)
        .filter((blk) => blk && blk.type === 'task_outcome')
        .map((blk) => blk.commissionId);
    assert.deepEqual(outcomeIds, ['c_early_1', 'c_early_2', 'c_surviving']);
});

test('failed host writes keep pending attach and staged standalone blocks for retry, and missing detailRef.commission is filled', () => {
    const h = createAdapterHarness({ mergeMessages: true });
    let failNextAppend = true;
    const origAppend = h.host.appendMessage.bind(h.host);
    h.host.appendMessage = (msg) => {
        if (failNextAppend) {
            failNextAppend = false;
            throw new Error('transient host failure');
        }
        return origAppend(msg);
    };

    // 1. Standalone delivery: staged block carries detailRef without commission (filled from commissionId).
    assert.equal(h.window.stageReactTaskOutcome({
        delivery_id: 'd_retry_solo',
        block: sampleOutcomeBlock({
            commissionId: 'c_fill_me',
            detailRef: { page: 'commission', tab: 'overview' },
        }),
    }), true);

    // First commit fails when host throws; staged entry must survive for retry.
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_retry_solo',
        mode: 'standalone',
    }), false);
    assert.equal(h.messages.length, 0);

    // Second commit with ID only succeeds using preserved staged block, and commission is auto-filled.
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_retry_solo',
        mode: 'standalone',
    }), true);
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].blocks[0].detailRef.commission, 'c_fill_me');

    // 2. Pending attach delivery: if first bubble appendMessage fails, pending queue must not be dropped or committed.
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_retry_attach',
        block: sampleOutcomeBlock({ commissionId: 'c_retry_attach' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_retry_attach',
        mode: 'attach',
        turn_id: 't_retry',
    }), true);

    failNextAppend = true;
    h.window._nekoAssistantTurnId = 't_retry';
    h.window.appendMessage('Will fail once.', 'assistant', true);
    assert.equal(h.messages.length, 1); // still only standalone card

    // Next attempt succeeds and attaches the preserved pending outcome block.
    h.window.appendMessage('Second try succeeds.', 'assistant', true);
    assert.equal(h.messages.length, 2);
    assert.equal(h.messages[1].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_retry_attach'), true);
});

test('renderStructuredAssistantMessage keeps earlier bubbles and outcomes intact when host update or append fails, then collapses on retry', () => {
    const h = createAdapterHarness({
        mergeMessages: false,
        looksLikeStructuredRichText: (text) => typeof text === 'string' && text.includes('```'),
    });
    h.window._nekoAssistantTurnId = 't_fail_collapse';

    h.window.createAssistantBubble('First sentence.', { turnId: 't_fail_collapse' });
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_fc1',
        block: sampleOutcomeBlock({ commissionId: 'c_fc1' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_fc1',
        mode: 'attach',
        turn_id: 't_fail_collapse',
    }), true);

    h.window.createAssistantBubble('Second sentence.', { turnId: 't_fail_collapse' });
    assert.equal(h.messages.length, 2);

    // Fail the first updateMessage during structured upgrade.
    let failUpdate = true;
    const origUpdate = h.host.updateMessage.bind(h.host);
    h.host.updateMessage = (id, patch) => {
        if (failUpdate) {
            failUpdate = false;
            throw new Error('transient update failure');
        }
        return origUpdate(id, patch);
    };

    h.window._assistantTurnFullText = 'First sentence. Second sentence.';
    h.window.appendMessage('\n```js\n1 + 1\n```', 'assistant', false);

    // Earlier bubble and window bubble tracking must stay untouched after failure.
    assert.equal(h.messages.length, 2);
    assert.equal(h.window.currentTurnAssistantBubbles.length, 2);
    assert.equal(h.messages[0].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_fc1'), true);

    // Next structured chunk succeeds, preserves c_fc1, and collapses earlier bubble.
    h.window.appendMessage('\n// ok', 'assistant', false);
    assert.equal(h.messages.length, 1);
    assert.equal(h.window.currentTurnAssistantBubbles.length, 1);
    assert.equal(h.messages[0].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_fc1'), true);
});

test('realistic spoken split mutes earlier bubbles in the same segment without disturbing prior segments on the same turnId', () => {
    const h = createAdapterHarness({ mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_seg_iso';

    // Segment 1: two bubbles in one split segment
    h.window.createAssistantBubble('Intro.', { turnId: 't_seg_iso' });
    h.window._assistantTurnSpokenText = 'Intro.';
    h.window._assistantTurnSpokenSplit = true;
    h.window.createAssistantBubble('Long UI table.', { turnId: 't_seg_iso' });
    h.window.appendMessage('Done', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });
    assert.equal(h.messages.length, 2);
    assert.equal(h.messages[0].spokenStreamText, '');
    assert.equal(h.messages[1].spokenStreamText, 'Intro. Done');

    // Segment 2 on the same turnId (isNewMessage = true resets segment bubbles only)
    h.window.appendMessage('Second segment UI details.', 'assistant', true, { tts_enabled: false });
    h.window.createAssistantBubble('Second segment UI details.', { turnId: 't_seg_iso' });
    h.window.appendMessage('Intro. Done again', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
    });
    // Segment 1's active bubble keeps its own spokenStreamText untouched!
    assert.equal(h.messages[1].spokenStreamText, 'Intro. Done');
    assert.equal(h.messages.at(-1).spokenStreamText, 'Intro. Done again');
});

test('pending host queue stops batch on transient failure to preserve FIFO order and drops item only after retries exhaust', () => {
    const h = createAdapterHarness({ hostReady: false, mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_queued_flush';

    // Host is not mounted yet: queue two same-turn assistant bubbles (A with outcome, B) plus a standalone card.
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_q_attach',
        block: sampleOutcomeBlock({ commissionId: 'c_q_attach' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_q_attach',
        mode: 'attach',
        turn_id: 't_queued_flush',
    }), true);
    const bubbleA = h.window.createAssistantBubble('Queued bubble A.', { turnId: 't_queued_flush' });
    const bubbleB = h.window.createAssistantBubble('Queued bubble B.', { turnId: 't_queued_flush' });

    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_q_solo',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_q_solo' }),
    }), true);
    assert.equal(h.messages.length, 0);

    // Mount host whose first appendMessage throws on bubble A, then succeeds on retry.
    let failFirst = true;
    const origAppend = h.host.appendMessage.bind(h.host);
    h.host.appendMessage = (msg) => {
        if (failFirst) {
            failFirst = false;
            throw new Error('transient flush error');
        }
        return origAppend(msg);
    };
    h.window.reactChatWindowHost = h.host;

    // First flush: bubble A fails, so the batch stops immediately and keeps [A, B, solo] in order.
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 0);

    // Second flush: [A, B, solo] flush in exact original FIFO order without reversing A and B.
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 3);
    assert.equal(h.messages[0].id, bubbleA.dataset.reactChatMessageId);
    assert.equal(h.messages[1].id, bubbleB.dataset.reactChatMessageId);
    assert.equal(h.messages[2].id, 'task-outcome-d_q_solo');
    assert.equal(
        h.messages[0].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_q_attach'),
        true,
    );

    // Now verify an item that permanently fails is dropped after 3 retries and unblocks later queued items.
    const h2 = createAdapterHarness({ hostReady: false, mergeMessages: false });
    h2.window._nekoAssistantTurnId = 't_exhaust';
    const badRef = h2.window.createAssistantBubble('Bad bubble', { turnId: 't_exhaust' });
    const goodRef = h2.window.createAssistantBubble('Good bubble', { turnId: 't_exhaust' });
    const badId = badRef.dataset.reactChatMessageId;
    const goodId = goodRef.dataset.reactChatMessageId;
    const origAppend2 = h2.host.appendMessage.bind(h2.host);
    h2.host.appendMessage = (msg) => {
        if (msg.id === badId) throw new Error('permanent failure');
        return origAppend2(msg);
    };
    h2.window.reactChatWindowHost = h2.host;

    // Attempts 1, 2, 3 keep bad item at head and hold good item behind it.
    h2.window._tryFlushPendingHostMessages();
    h2.window._tryFlushPendingHostMessages();
    h2.window._tryFlushPendingHostMessages();
    assert.equal(h2.messages.length, 0);

    // Attempt 4 exceeds retry cap (3): bad item is dropped and good item flushes immediately.
    h2.window._tryFlushPendingHostMessages();
    assert.equal(h2.messages.length, 1);
    assert.equal(h2.messages[0].id, goodId);
});

test('_syncSpokenStreamTextToActiveBubble keeps earlier bubble spokenStreamText when active bubble write fails', () => {
    const h = createAdapterHarness({ mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_mute_after_write';

    // Bubble A is written and holds spoken text.
    h.window.createAssistantBubble('Segment part A.', { turnId: 't_mute_after_write' });
    h.window.appendMessage('Initial spoken', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].spokenStreamText, 'Initial spoken');

    // Bubble B fails host.appendMessage, so B does not exist in host or pending queue.
    const origAppend = h.host.appendMessage.bind(h.host);
    let failNextAppend = true;
    h.host.appendMessage = (msg) => {
        if (failNextAppend) {
            failNextAppend = false;
            throw new Error('append failed for bubble B');
        }
        return origAppend(msg);
    };
    h.window.createAssistantBubble('Segment part B.', { turnId: 't_mute_after_write' });
    assert.equal(h.messages.length, 1);

    // Subsequent spoken-only delta targets missing B: A must NOT be muted because B failed to receive it.
    h.window.appendMessage(' more', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
    });
    assert.equal(h.messages[0].spokenStreamText, 'Initial spoken');

    // Once a new bubble C succeeds, C owns the cumulative spoken text and A is muted cleanly.
    h.window.createAssistantBubble('Segment part C.', { turnId: 't_mute_after_write' });
    h.window.appendMessage(' final', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
    });
    assert.equal(h.messages.length, 2);
    assert.equal(h.messages[0].spokenStreamText, '');
    assert.equal(h.messages[1].spokenStreamText, 'Initial spoken more final');
});

test('openReactPowerDetail bridges to AgentHUD.openPowerWindow and returns undefined for Zod void check', () => {
    const h = createAdapterHarness();
    const ref = { page: 'commission', commission: 'c_77', tab: 'diff' };
    const result = h.window.openReactPowerDetail(ref);
    assert.equal(result, undefined);
    assert.deepEqual(JSON.parse(JSON.stringify(h.openedPowerRefs)), [ref]);
});

test('queued bubble defers muting earlier segment bubbles until host flush succeeds and never mutes if dropped', () => {
    // Part A: B is queued behind a blocker and eventually exhausts retries -> A stays unmuted.
    const h1 = createAdapterHarness({ mergeMessages: false });
    h1.window._nekoAssistantTurnId = 't_defer_drop';
    h1.window.createAssistantBubble('Bubble A body', { turnId: 't_defer_drop' });
    h1.window.appendMessage('Spoken A', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });
    assert.equal(h1.messages.length, 1);
    assert.equal(h1.messages[0].spokenStreamText, 'Spoken A');

    // Queue a standalone blocker while host is momentarily unavailable, then remount a host that rejects B permanently.
    h1.window.reactChatWindowHost = null;
    h1.window.commitReactTaskOutcome({
        delivery_id: 'd_blocker_drop',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_blocker_drop' }),
    });
    let failBlockerOnce = true;
    const origAppend1 = h1.host.appendMessage.bind(h1.host);
    let queuedBId = '';
    h1.host.appendMessage = (msg) => {
        if (msg.id === 'task-outcome-d_blocker_drop' && failBlockerOnce) {
            failBlockerOnce = false;
            throw new Error('blocker transient fail');
        }
        if (queuedBId && msg.id === queuedBId) {
            throw new Error('permanent fail for bubble B');
        }
        return origAppend1(msg);
    };
    h1.window.reactChatWindowHost = h1.host;

    // Creating B triggers flush (blocker fails once), so B queues behind blocker with deferred mute [A].
    const refB = h1.window.createAssistantBubble('Bubble B body', { turnId: 't_defer_drop' });
    queuedBId = refB.dataset.reactChatMessageId;
    assert.equal(h1.messages[0].spokenStreamText, 'Spoken A');

    // A spoken-only delta patching queued B must still NOT mute A before B reaches host.
    h1.window.appendMessage(' more', 'assistant', false, { ui_enabled: false, tts_enabled: true });
    assert.equal(h1.messages[0].spokenStreamText, 'Spoken A');

    // Exhaust retries for B (1: blocker succeeds & B fails #1; 2: B fails #2; 3: B fails #3; 4: B dropped).
    h1.window._tryFlushPendingHostMessages();
    h1.window._tryFlushPendingHostMessages();
    h1.window._tryFlushPendingHostMessages();
    h1.window._tryFlushPendingHostMessages();
    assert.equal(h1.messages.some((m) => m.id === queuedBId), false);
    assert.equal(h1.messages[0].spokenStreamText, 'Spoken A');

    // Part B: B2 is queued in Segment 1, Segment 2 starts before B2 flushes -> flushing B2 only mutes Segment 1's A2.
    const h2 = createAdapterHarness({ mergeMessages: false });
    h2.window._nekoAssistantTurnId = 't_defer_ok';
    const refA2 = h2.window.createAssistantBubble('Seg1 A2', { turnId: 't_defer_ok' });
    h2.window.appendMessage('Seg1 spoken', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });
    h2.window.reactChatWindowHost = null;
    const refB2 = h2.window.createAssistantBubble('Seg1 B2', { turnId: 't_defer_ok' });
    // Still unmuted while B2 has not flushed yet.
    assert.equal(h2.messages.find((m) => m.id === refA2.dataset.reactChatMessageId).spokenStreamText, 'Seg1 spoken');

    // Start Segment 2 while B2 is still queued, then mount host and flush B2.
    h2.window.reactChatWindowHost = h2.host;
    let holdB2Once = true;
    const origAppend2 = h2.host.appendMessage.bind(h2.host);
    h2.host.appendMessage = (msg) => {
        if (msg.id === refB2.dataset.reactChatMessageId && holdB2Once) {
            holdB2Once = false;
            throw new Error('hold B2 once');
        }
        return origAppend2(msg);
    };
    h2.window.appendMessage('Seg2 UI', 'assistant', true, { tts_enabled: false });
    const refC = h2.window.createAssistantBubble('Seg2 C', { turnId: 't_defer_ok' });
    h2.window.appendMessage('Seg2 spoken', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });

    // Now flush succeeds: B2 and C enter host; B2 mutes ONLY its captured Segment-1 bubble A2, leaving C untouched.
    h2.window._tryFlushPendingHostMessages();
    const msgA2 = h2.messages.find((m) => m.id === refA2.dataset.reactChatMessageId);
    const msgB2 = h2.messages.find((m) => m.id === refB2.dataset.reactChatMessageId);
    const msgC = h2.messages.find((m) => m.id === refC.dataset.reactChatMessageId);
    assert.equal(msgA2.spokenStreamText, '');
    assert.equal(msgB2.spokenStreamText, 'Seg1 spoken');
    assert.equal(msgC.spokenStreamText, 'Seg2 spoken');
});

test('attach targets newer pending same-turn bubble over earlier host bubble and still falls back to host bubble', () => {
    const h = createAdapterHarness({ mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_mixed_target';

    // Bubble A is already in host.
    const refA = h.window.createAssistantBubble('Bubble A in host', { turnId: 't_mixed_target' });
    assert.equal(h.messages.length, 1);

    // Put a newer same-turn Bubble B into the pending queue (host momentarily unavailable).
    h.window.reactChatWindowHost = null;
    const refB = h.window.createAssistantBubble('Bubble B in pending', { turnId: 't_mixed_target' });
    h.window.reactChatWindowHost = h.host;

    // Commit attach while B is still pending -> must attach to newer B, not older A in host.
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_attach_newer_pending',
        mode: 'attach',
        turn_id: 't_mixed_target',
        block: sampleOutcomeBlock({ commissionId: 'c_newer_b' }),
    }), true);

    assert.equal(h.messages[0].blocks.some((b) => b.type === 'task_outcome'), false);

    // Flush pending queue: B enters host carrying the attached task_outcome.
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 2);
    assert.equal(h.messages[0].id, refA.dataset.reactChatMessageId);
    assert.equal(h.messages[1].id, refB.dataset.reactChatMessageId);
    assert.equal(
        h.messages[1].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_newer_b'),
        true,
    );

    // When no newer pending bubble exists, attach still targets the latest host bubble.
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_attach_host_only',
        mode: 'attach',
        turn_id: 't_mixed_target',
        block: sampleOutcomeBlock({ commissionId: 'c_host_only' }),
    }), true);
    assert.equal(
        h.messages[1].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_host_only'),
        true,
    );
});

test('standalone task_outcome queues behind retrying backlog to preserve FIFO order and writes directly when clear', () => {
    const h = createAdapterHarness({ hostReady: false, mergeMessages: false });
    // Queue standalone A while host is not ready.
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_sa',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_sa' }),
    }), true);

    // Mount host where A fails twice before succeeding.
    let failACount = 2;
    const origAppend = h.host.appendMessage.bind(h.host);
    h.host.appendMessage = (msg) => {
        if (msg.id === 'task-outcome-d_sa' && failACount > 0) {
            failACount -= 1;
            throw new Error('transient fail on A');
        }
        return origAppend(msg);
    };
    h.window.reactChatWindowHost = h.host;

    // First flush keeps A retrying in queue.
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 0);

    // Standalone B arrives while A is still retrying -> flush fails A again, so B queues BEHIND A (never bypasses A).
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_sb',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_sb' }),
    }), true);
    assert.equal(h.messages.length, 0);

    // Retry flush now succeeds: A and B appear in strict [A, B] order.
    h.window._tryFlushPendingHostMessages();
    assert.deepEqual(
        h.messages.map((m) => m.id),
        ['task-outcome-d_sa', 'task-outcome-d_sb'],
    );

    // With queue now clear, standalone C writes directly to host immediately.
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_sc',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_sc' }),
    }), true);
    assert.deepEqual(
        h.messages.map((m) => m.id),
        ['task-outcome-d_sa', 'task-outcome-d_sb', 'task-outcome-d_sc'],
    );
});

test('spoken-only first frame after turn_end starts a fresh segment without overwriting prior segment spokenStreamText', () => {
    const h = createAdapterHarness({ mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_post_seal';

    // Segment 1 completes with its own spoken summary.
    h.window.createAssistantBubble('Segment 1 UI body.', { turnId: 't_post_seal' });
    h.window.appendMessage('Seg1 spoken', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].spokenStreamText, 'Seg1 spoken');

    // Seal Segment 1 (simulating turn_end), then arrive Segment 2 starting with spoken-only frames first.
    h.window._assistantTurnEndSealed = true;
    h.window.appendMessage('Seg2 spoken part1', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        turn_id: 't_post_seal',
    });
    h.window.appendMessage(' part2', 'assistant', false, {
        ui_enabled: false,
        tts_enabled: true,
        turn_id: 't_post_seal',
    });

    // Segment 1 bubble must NOT be overwritten; Segment 2 keeps its own spoken buffer.
    assert.equal(h.messages[0].spokenStreamText, 'Seg1 spoken');
    assert.equal(h.window.getAssistantTurnSpokenText(), 'Seg2 spoken part1 part2');

    // When Segment 2 creates its UI bubble, it carries Segment 2's spoken summary while Segment 1 stays intact.
    h.window.createAssistantBubble('Segment 2 UI body.', { turnId: 't_post_seal' });
    assert.equal(h.messages.length, 2);
    assert.equal(h.messages[0].spokenStreamText, 'Seg1 spoken');
    assert.equal(h.messages[1].spokenStreamText, 'Seg2 spoken part1 part2');
});

test('dropping a queued message after 4 consecutive flush failures un-commits its task_outcome so retry recovers cleanly', () => {
    // Part 1: Queued assistant bubble with attached task_outcome fails 4 times and is dropped, then recovers.
    const h1 = createAdapterHarness({ hostReady: false, mergeMessages: false });
    h1.window._nekoAssistantTurnId = 't_drop_recover';
    const attachBlock = sampleOutcomeBlock({ commissionId: 'c_drop_attach' });
    h1.window.stageReactTaskOutcome({ delivery_id: 'd_drop_attach', block: attachBlock });
    assert.equal(h1.window.commitReactTaskOutcome({
        delivery_id: 'd_drop_attach',
        mode: 'attach',
        turn_id: 't_drop_recover',
    }), true);
    h1.window.createAssistantBubble('Queued bubble that fails 4 times', { turnId: 't_drop_recover' });

    let shouldFail = true;
    const origAppend1 = h1.host.appendMessage.bind(h1.host);
    h1.host.appendMessage = (msg) => {
        if (shouldFail) throw new Error('persistent host error');
        return origAppend1(msg);
    };
    h1.window.reactChatWindowHost = h1.host;

    // 4 consecutive failures exhaust retry budget (3) and drop the queued bubble.
    h1.window._tryFlushPendingHostMessages();
    h1.window._tryFlushPendingHostMessages();
    h1.window._tryFlushPendingHostMessages();
    h1.window._tryFlushPendingHostMessages();
    assert.equal(h1.messages.length, 0);

    // Host recovers: pending attach was restored and _committedDeliveryIds was cleared, so next bubble or retry succeeds.
    shouldFail = false;
    h1.window.createAssistantBubble('Recovered bubble', { turnId: 't_drop_recover' });
    assert.equal(h1.messages.length, 1);
    assert.equal(
        h1.messages[0].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_drop_attach'),
        true,
    );

    // Part 2: Queued standalone card fails 4 times and is dropped, then subsequent commit recovers using restored staged block.
    const h2 = createAdapterHarness({ hostReady: false, mergeMessages: false });
    assert.equal(h2.window.commitReactTaskOutcome({
        delivery_id: 'd_drop_solo',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_drop_solo' }),
    }), true);

    let failSolo = true;
    const origAppend2 = h2.host.appendMessage.bind(h2.host);
    h2.host.appendMessage = (msg) => {
        if (failSolo) throw new Error('persistent standalone error');
        return origAppend2(msg);
    };
    h2.window.reactChatWindowHost = h2.host;

    h2.window._tryFlushPendingHostMessages();
    h2.window._tryFlushPendingHostMessages();
    h2.window._tryFlushPendingHostMessages();
    h2.window._tryFlushPendingHostMessages();
    assert.equal(h2.messages.length, 0);

    // Host recovers: retry commit by delivery_id alone succeeds and is NOT blocked as already committed.
    failSolo = false;
    assert.equal(h2.window.commitReactTaskOutcome({
        delivery_id: 'd_drop_solo',
        mode: 'standalone',
    }), true);
    assert.equal(h2.messages.length, 1);
    assert.equal(h2.messages[0].id, 'task-outcome-d_drop_solo');
});

test('createAssistantBubble prepares pending task_outcomes after flushing so bubble B immediately receives D when flush drops bubble A', () => {
    const h = createAdapterHarness({ hostReady: false, mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_flush_order';

    h.window.stageReactTaskOutcome({
        delivery_id: 'd_flush_drop',
        block: sampleOutcomeBlock({ commissionId: 'c_flush_drop' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_flush_drop',
        mode: 'attach',
        turn_id: 't_flush_order',
    }), true);
    const refA = h.window.createAssistantBubble('Bubble A failing permanently', { turnId: 't_flush_order' });
    const idA = refA.dataset.reactChatMessageId;

    // Host rejects bubble A on every flush attempt, while accepting bubble B.
    const origAppend = h.host.appendMessage.bind(h.host);
    h.host.appendMessage = (msg) => {
        if (msg.id === idA) throw new Error('permanent failure on bubble A');
        return origAppend(msg);
    };
    h.window.reactChatWindowHost = h.host;

    // Attempts 1, 2, 3 keep bubble A in _pendingHostMessages.
    h.window._tryFlushPendingHostMessages();
    h.window._tryFlushPendingHostMessages();
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 0);

    // Creating bubble B runs attempt 4 via _tryFlushPendingHostMessages() FIRST, dropping A and restoring D,
    // so bubble B immediately picks up D and renders it to host.
    const refB = h.window.createAssistantBubble('Bubble B receives restored D', { turnId: 't_flush_order' });
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].id, refB.dataset.reactChatMessageId);
    assert.equal(
        h.messages[0].blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_flush_drop'),
        true,
    );
});

test('withdraw cancels queued pending outcome delivery and restore metadata while keeping un-withdrawn outcomes and rendered host cards', () => {
    const h = createAdapterHarness({ mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_withdraw_pending';

    // Already-rendered standalone card in host must stay untouched when withdrawn.
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_rendered',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_rendered' }),
    }), true);
    assert.equal(h.messages.length, 1);

    // Host goes unavailable: queue assistant bubble A with two outcomes (d_withdraw + d_keep) and a queued standalone card.
    h.window.reactChatWindowHost = null;
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_withdraw',
        block: sampleOutcomeBlock({ commissionId: 'c_withdrawn' }),
    });
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_keep',
        block: sampleOutcomeBlock({ commissionId: 'c_kept' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_withdraw',
        mode: 'attach',
        turn_id: 't_withdraw_pending',
    }), true);
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_keep',
        mode: 'attach',
        turn_id: 't_withdraw_pending',
    }), true);
    const refA = h.window.createAssistantBubble('Queued bubble A', { turnId: 't_withdraw_pending' });
    const idA = refA.dataset.reactChatMessageId;

    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_solo_withdraw',
        mode: 'standalone',
        block: sampleOutcomeBlock({ commissionId: 'c_solo_withdrawn' }),
    }), true);

    // Withdraw d_withdraw, d_solo_withdraw, and already-rendered d_rendered.
    assert.equal(h.window.commitReactTaskOutcome({ delivery_id: 'd_withdraw', mode: 'withdraw' }), true);
    assert.equal(h.window.commitReactTaskOutcome({ delivery_id: 'd_solo_withdraw', mode: 'withdraw' }), true);
    assert.equal(h.window.commitReactTaskOutcome({ delivery_id: 'd_rendered', mode: 'withdraw' }), true);

    // Already-rendered card in host is preserved.
    assert.equal(h.messages.some((m) => m.id === 'task-outcome-d_rendered'), true);

    // Remount host where bubble A fails 4 times and is dropped, then bubble B arrives for the same turn.
    const origAppend = h.host.appendMessage.bind(h.host);
    h.host.appendMessage = (msg) => {
        if (msg.id === idA) throw new Error('permanent fail on A');
        return origAppend(msg);
    };
    h.window.reactChatWindowHost = h.host;

    h.window._tryFlushPendingHostMessages();
    h.window._tryFlushPendingHostMessages();
    h.window._tryFlushPendingHostMessages();
    h.window._tryFlushPendingHostMessages();

    // Queued standalone d_solo_withdraw must have been removed and never rendered.
    assert.equal(h.messages.some((m) => m.id === 'task-outcome-d_solo_withdraw'), false);

    // Bubble B receives ONLY un-withdrawn c_kept, NOT withdrawn c_withdrawn.
    const refB = h.window.createAssistantBubble('Bubble B after drop', { turnId: 't_withdraw_pending' });
    const msgB = h.messages.find((m) => m.id === refB.dataset.reactChatMessageId);
    assert.ok(msgB);
    assert.equal(
        msgB.blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_kept'),
        true,
    );
    assert.equal(
        msgB.blocks.some((b) => b.type === 'task_outcome' && b.commissionId === 'c_withdrawn'),
        false,
    );
});

test('flushing already-queued bubble B attaches task_outcome D restored when earlier queued bubble A drops on 4th failure', () => {
    const h = createAdapterHarness({ hostReady: false, mergeMessages: false });
    h.window._nekoAssistantTurnId = 't_both_queued';

    // Host is not mounted: queue bubble A (carrying D) and bubble B (already in _pendingHostMessages) for the same turn.
    h.window.stageReactTaskOutcome({
        delivery_id: 'd_queued_restore',
        block: sampleOutcomeBlock({ commissionId: 'c_queued_restore' }),
    });
    assert.equal(h.window.commitReactTaskOutcome({
        delivery_id: 'd_queued_restore',
        mode: 'attach',
        turn_id: 't_both_queued',
    }), true);
    const refA = h.window.createAssistantBubble('Already queued bubble A', { turnId: 't_both_queued' });
    const refB = h.window.createAssistantBubble('Already queued bubble B', { turnId: 't_both_queued' });
    const idA = refA.dataset.reactChatMessageId;
    const idB = refB.dataset.reactChatMessageId;
    assert.equal(h.messages.length, 0);

    // Host permanently rejects A, fails B once transiently, then accepts B on retry.
    const origAppend = h.host.appendMessage.bind(h.host);
    let failBOnce = true;
    h.host.appendMessage = (msg) => {
        if (msg.id === idA) throw new Error('permanent failure on A');
        if (msg.id === idB && failBOnce) {
            failBOnce = false;
            throw new Error('transient failure on B');
        }
        return origAppend(msg);
    };
    h.window.reactChatWindowHost = h.host;

    // Attempts 1, 2, 3 hold [A, B] in queue.
    h.window._tryFlushPendingHostMessages();
    h.window._tryFlushPendingHostMessages();
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 0);

    // Attempt 4 drops A (restoring D), immediately attaches D to already-queued B, then B fails once transiently.
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 0);

    // Attempt 5 flushes B cleanly with D attached exactly once (no duplicate outcome blocks).
    h.window._tryFlushPendingHostMessages();
    assert.equal(h.messages.length, 1);
    assert.equal(h.messages[0].id, idB);
    const matchingOutcomes = h.messages[0].blocks.filter(
        (b) => b.type === 'task_outcome' && b.commissionId === 'c_queued_restore',
    );
    assert.equal(matchingOutcomes.length, 1);
});
