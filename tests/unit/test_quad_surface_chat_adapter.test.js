'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ADAPTER_PATH = path.resolve(__dirname, '..', '..', 'static', 'app', 'app-chat-adapter.js');
const ADAPTER_SOURCE = fs.readFileSync(ADAPTER_PATH, 'utf8');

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
        appChatTextUtils: { looksLikeStructuredRichText: () => false },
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

    h.window.appendMessage('First part. ', 'gemini', true);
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
    h.window.appendMessage('Second part.', 'gemini', false);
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
    h.window.appendMessage('All done!', 'gemini', true);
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
    h.window.appendMessage('Opening line.', 'gemini', true);
    assert.equal(h.subtitleUpdates.at(-1), 'Opening line.');
    assert.equal(h.captionEvents.at(-1).text, 'Opening line.');

    // 2. UI-only detail piece (tts_enabled: false): enters bubble, NOT subtitle or compact caption
    const subCountBefore = h.subtitleUpdates.length;
    const capCountBefore = h.captionEvents.length;
    h.window.appendMessage(' Long code details.', 'gemini', false, { tts_enabled: false });
    assert.equal(h.messages[0].blocks[0].text, 'Opening line. Long code details.');
    assert.equal(h.subtitleUpdates.length, subCountBefore);
    assert.equal(h.captionEvents.length, capCountBefore);

    // 3. Spoken-only summary piece (ui_enabled: false, tts_enabled: true): updates spokenStreamText & caption, not bubble body
    h.window.appendMessage('Here is the spoken summary.', 'gemini', false, {
        ui_enabled: false,
        tts_enabled: true,
        tts_cutover: true,
    });
    assert.equal(h.messages[0].blocks[0].text, 'Opening line. Long code details.');
    assert.equal(h.messages[0].spokenStreamText, 'Opening line. Here is the spoken summary.');
    assert.equal(h.subtitleUpdates.at(-1), 'Opening line. Here is the spoken summary.');
    assert.equal(h.captionEvents.at(-1).text, 'Opening line. Here is the spoken summary.');
});

test('openReactPowerDetail bridges to AgentHUD.openPowerWindow and returns undefined for Zod void check', () => {
    const h = createAdapterHarness();
    const ref = { page: 'commission', commission: 'c_77', tab: 'diff' };
    const result = h.window.openReactPowerDetail(ref);
    assert.equal(result, undefined);
    assert.deepEqual(JSON.parse(JSON.stringify(h.openedPowerRefs)), [ref]);
});
