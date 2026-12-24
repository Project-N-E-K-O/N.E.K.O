const { readWebSocketSource, handlerBody } = require('../support/websocket-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const i18nSource = fs.readFileSync(path.join(root, 'static/i18n-i18next.js'), 'utf8');
const wsSource = readWebSocketSource();
const LOCALES = ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW'];

function loadTranslateStatusMessage(locale) {
    const errors = require(path.join(root, 'static/locales', `${locale}.json`)).errors;
    const start = i18nSource.indexOf('    function looksLikeApiKeyRejected(');
    const end = i18nSource.indexOf('\n})();', start);
    assert.ok(start >= 0 && end > start, 'Failed to extract translateStatusMessage');
    const ctx = {
        window: {},
        i18next: {
            t(key) {
                if (key.startsWith('errors.')) {
                    const sub = key.slice('errors.'.length);
                    return errors[sub] || key;
                }
                return key;
            },
        },
    };
    vm.runInNewContext(`${i18nSource.slice(start, end)}\nglobalThis.__tx = translateStatusMessage;`, ctx);
    return ctx.__tx;
}

function buildWebsocketStatusHarness(locale) {
    const translateStatusMessage = loadTranslateStatusMessage(locale);
    const localeJson = require(path.join(root, 'static/locales', `${locale}.json`));

    const helperStart = wsSource.indexOf('    function flushRealisticBufferOnTurnEnd() {');
    const helperEnd = wsSource.indexOf('    function clearPendingUserActivityCancel()', helperStart);
    assert.ok(helperStart >= 0 && helperEnd > helperStart, 'Failed to slice partial policy defer helpers');

    const statusStart = wsSource.indexOf("            var criticalErrorCodes = ['SESSION_START_CRITICAL'");
    const statusEnd = wsSource.indexOf("            if (statusCode === 'CHARACTER_DISCONNECTED')", statusStart);
    assert.ok(statusStart >= 0 && statusEnd > statusStart, 'Failed to slice status handler');

    const discard = handlerBody(wsSource, 'response_discarded');
    const discardStart = discard.indexOf('var _isResponseTooLong = false;');
    assert.ok(discardStart >= 0, 'Failed to slice response_discarded tail');

    const turnAbandonedStart = wsSource.indexOf("if (response.data === 'turn abandoned') {");
    const turnAbandonedEnd = wsSource.indexOf('// -------- system turn end (agent_callback', turnAbandonedStart);
    assert.ok(turnAbandonedStart >= 0 && turnAbandonedEnd > turnAbandonedStart, 'Failed to slice turn abandoned handler');

    const resolveReqStart = wsSource.indexOf('    function normalizeAssistantTurnId(turnId) {');
    const resolveReqEnd = wsSource.indexOf('    function isVisitAssistantMirrorResponse(response) {', resolveReqStart);
    assert.ok(resolveReqStart >= 0 && resolveReqEnd > resolveReqStart, 'Failed to slice assistant requestId resolvers');

    const assistantReqTrackStart = wsSource.indexOf('            var assistantResponseRequestId = resolveAssistantRequestId(');
    const assistantReqTrackEnd = wsSource.indexOf('            if (!S.assistantTurnId', assistantReqTrackStart);
    assert.ok(assistantReqTrackStart >= 0 && assistantReqTrackEnd > assistantReqTrackStart, 'Failed to slice assistant_response requestId tracking');

    const toasts = [];
    const appendedStatus = [];
    const outputTimeline = [];
    const clearedRollbacks = [];
    let hidePreparingCount = 0;
    let stickerTurnStateNotifyCount = 0;
    const S = {
        pendingTextTurnSubmitAt: 123456,
        _lastAutoCloseMicToastAt: 0,
        assistantTurnRequestId: null,
    };
    const listeners = {};
    const window = {
        _assistantReplyVersion: 1,
        _assistantReplyQueue: [],
        _assistantReplyBuffer: '',
        _isProcessingRealisticQueue: false,
        addEventListener(name, fn) {
            listeners[name] = listeners[name] || [];
            listeners[name].push(fn);
        },
        dispatchEvent(evt) {
            const list = listeners[evt.type] || [];
            for (const fn of list) fn(evt);
        },
        t(key) {
            const parts = key.split('.');
            let cur = localeJson;
            for (const p of parts) cur = cur && cur[p];
            return typeof cur === 'string' ? cur : key;
        },
        translateStatusMessage,
        hideVoicePreparingToast() {
            hidePreparingCount += 1;
        },
        showStatusToast(message, duration, options) {
            toasts.push({ message, duration, options });
        },
        reactChatWindowHost: {
            rollbackLastDraft() {},
            clearPendingRollbackDraft(id) {
                clearedRollbacks.push(id || null);
            },
        },
        _lastSubmittedRequestId: 'req-1',
        _lastSubmittedText: 'sensitive text',
    };

    const scheduledTimers = [];
    const clearedTimerIds = [];
    let nextTimerId = 1;
    function fakeSetTimeout(fn, ms) {
        const id = nextTimerId++;
        scheduledTimers.push({ id, fn, ms, cleared: false });
        return id;
    }
    function fakeClearTimeout(id) {
        clearedTimerIds.push(id);
        const entry = scheduledTimers.find(t => t.id === id);
        if (entry) entry.cleared = true;
    }

    const helperScope = {
        window,
        S,
        appendAssistantStatusMessage: text => {
            appendedStatus.push(text);
            outputTimeline.push(text);
        },
        resolveAssistantLifecycleTurnId: () => 'turn-1',
        emitAssistantLifecycleEvent: () => {},
        setTimeout: fakeSetTimeout,
        clearTimeout: fakeClearTimeout,
        console: { log() {}, warn() {}, error() {} },
        document: { getElementById() { return null; } },
    };
    window.processRealisticQueue = function () {
        while (Array.isArray(window._assistantReplyQueue) && window._assistantReplyQueue.length > 0) {
            const item = window._assistantReplyQueue.shift();
            if (item && item.text) outputTimeline.push(item.text);
        }
        window._isProcessingRealisticQueue = false;
        window.dispatchEvent({ type: 'neko-realistic-queue-idle' });
    };
    window.AssistantTurnPipeline = {
        getVersion() {
            return Number(window._assistantReplyVersion) || 0;
        },
        hasPendingOutputBacklog() {
            return (
                !!window._isProcessingRealisticQueue
                || (Array.isArray(window._assistantReplyQueue) && window._assistantReplyQueue.length > 0)
                || Boolean(window._assistantReplyBuffer && window._assistantReplyBuffer.trim())
            );
        },
        flushAndSealTurnEnd(endingTurnId) {
            if (window._assistantReplyBuffer && window._assistantReplyBuffer.trim()) {
                window._assistantReplyQueue.push({
                    text: window._assistantReplyBuffer.trim(),
                    turnId: endingTurnId || null,
                });
                window._assistantReplyBuffer = '';
            }
            if (window._assistantReplyQueue.length > 0 && !window._isProcessingRealisticQueue) {
                window.processRealisticQueue();
            }
        },
    };
    const helperFns = vm.runInNewContext(
        `${wsSource.slice(helperStart, helperEnd)}
        window.addEventListener('neko-realistic-queue-idle', function () { flushPendingPartialPolicyStatus(false); });
        ({ flushRealisticBufferOnTurnEnd, hasPendingRealisticOutputBacklog, clearPendingPartialPolicyStatus, clearPendingPartialPolicyStatusForRequest, flushPendingPartialPolicyStatus, schedulePartialPolicyStatusMessage });`,
        helperScope,
    );

    const notifyStickerTurnState = () => {
        stickerTurnStateNotifyCount += 1;
        window.dispatchEvent({ type: 'neko-sticker-turn-state' });
    };

    const statusRunner = vm.runInNewContext(
        `(function(response, statusCode, statusPayload, statusDetails, S, appendAssistantStatusMessage, clearPendingRollbackForRequest, chatContainer, schedulePartialPolicyStatusMessage, clearPendingPartialPolicyStatus) {
            ${wsSource.slice(statusStart, statusEnd)}
        })`,
        {
            window,
            notifyStickerTurnState,
            console: { log() {}, warn() {}, error() {} },
            document: { getElementById() { return null; } },
        },
    );

    const discardRunner = vm.runInNewContext(
        `(function(response, S, appendAssistantStatusMessage, chatContainer, clearPendingPartialPolicyStatus) {
            ${discard.slice(discardStart)}
        })`,
        {
            window,
            console: { log() {}, warn() {}, error() {} },
            document: { getElementById() { return null; } },
        },
    );

    const turnAbandonedRunner = vm.runInNewContext(
        `(function(response, clearPendingRollbackForRequest, clearPendingPartialPolicyStatusForRequest) {
            ${wsSource.slice(turnAbandonedStart, turnAbandonedEnd)}
            }
        })`,
        {
            window,
            console: { log() {}, warn() {}, error() {} },
        },
    );

    const assistantReqTrackRunner = vm.runInNewContext(
        `${wsSource.slice(resolveReqStart, resolveReqEnd)}
        (function(response, assistantResponseMeta, isNewMessage, sealedContinuation, S) {
            ${wsSource.slice(assistantReqTrackStart, assistantReqTrackEnd)}
        })`,
        {
            window,
            console: { log() {}, warn() {}, error() {} },
        },
    );

    return {
        S,
        window,
        toasts,
        appendedStatus,
        outputTimeline,
        clearedRollbacks,
        scheduledTimers,
        clearedTimerIds,
        flushRealisticBufferOnTurnEnd: helperFns.flushRealisticBufferOnTurnEnd,
        flushPendingPartialPolicyStatus: helperFns.flushPendingPartialPolicyStatus,
        getHidePreparingCount: () => hidePreparingCount,
        runStatus(payload, requestId) {
            const effectiveRequestId = arguments.length >= 2 ? requestId : 'req-1';
            const raw = JSON.stringify(payload);
            statusRunner(
                { type: 'status', message: raw, request_id: effectiveRequestId },
                payload.code,
                payload,
                payload.details || null,
                S,
                text => {
                    appendedStatus.push(text);
                    outputTimeline.push(text);
                },
                id => window.reactChatWindowHost.clearPendingRollbackDraft(id),
                () => null,
                helperFns.schedulePartialPolicyStatusMessage,
                helperFns.clearPendingPartialPolicyStatus,
            );
        },
        runDiscard(payload, requestId = 'req-1') {
            discardRunner(
                {
                    type: 'response_discarded',
                    will_retry: false,
                    request_id: requestId,
                    message: JSON.stringify(payload),
                },
                S,
                text => appendedStatus.push(text),
                () => null,
                helperFns.clearPendingPartialPolicyStatus,
            );
        },
        runTurnAbandoned(requestId) {
            const effectiveRequestId = arguments.length >= 1 ? requestId : 'req-1';
            turnAbandonedRunner(
                {
                    type: 'system',
                    data: 'turn abandoned',
                    request_id: effectiveRequestId,
                },
                id => window.reactChatWindowHost.clearPendingRollbackDraft(id),
                helperFns.clearPendingPartialPolicyStatusForRequest,
            );
        },
        runAssistantChunkMeta({ requestId = undefined, meta = undefined, turnId = 'turn-1', isNewMessage = true, sealedContinuation = false } = {}) {
            assistantReqTrackRunner(
                {
                    type: 'assistant_response',
                    request_id: requestId,
                    turn_id: turnId,
                    isNewMessage,
                },
                meta,
                isNewMessage,
                sealedContinuation,
                S,
            );
        },
    };
}

for (const locale of LOCALES) {
    test(`${locale}: translateStatusMessage formats policy violation cleanly without English prose`, () => {
        const tx = loadTranslateStatusMessage(locale);
        const msg = tx(JSON.stringify({
            code: 'API_POLICY_VIOLATION',
            details: {
                msg: 'LLM completion was blocked by upstream safety policy.',
                finish_reason: 'content_filter',
                block_reason: 'FinishReason.STOP',
            },
        }));
        assert.ok(!msg.includes('{{msg}}'), 'raw {{msg}} leaked');
        assert.ok(!msg.includes('LLM completion was blocked'), 'backend English prose leaked');
        assert.ok(msg.includes('[content_filter]'), `expected [content_filter] in ${msg}`);
        assert.ok(!msg.includes('STOP'), 'STOP must be suppressed');
        assert.ok(msg.includes('N.E.K.O.'), `expected N.E.K.O. disclaimer in ${msg}`);

        const partial = tx({
            code: 'API_POLICY_VIOLATION_PARTIAL',
            details: { finish_reason: 'SAFETY', block_reason: 'BlockedReason.SAFETY' },
        });
        assert.ok(partial.includes('[SAFETY]'), `expected deduplicated [SAFETY] in ${partial}`);
        assert.ok(!partial.includes('SAFETY / SAFETY'), 'duplicate reason token not deduplicated');
    });

    test(`${locale}: websocket status and response_discarded surface important toast + chat bubble`, () => {
        const h = buildWebsocketStatusHarness(locale);
        h.runStatus({ code: 'API_POLICY_VIOLATION', details: { finish_reason: 'content_filter' } }, 'req-1');

        assert.equal(h.getHidePreparingCount(), 1);
        assert.equal(h.S.pendingTextTurnSubmitAt, 0);
        assert.deepEqual(h.clearedRollbacks, ['req-1']);
        assert.equal(h.toasts.length, 1);
        assert.equal(h.toasts[0].duration, 8000);
        assert.equal(h.toasts[0].options.important, true);
        assert.ok(h.toasts[0].message.includes('[content_filter]'));
        assert.equal(h.appendedStatus.length, 1);
        assert.equal(h.appendedStatus[0], h.toasts[0].message);

        h.runDiscard({ code: 'API_POLICY_VIOLATION', details: { finish_reason: 'content_filtering' } }, 'req-2');
        assert.equal(h.toasts.length, 2);
        assert.equal(h.toasts[1].duration, 8000);
        assert.equal(h.toasts[1].options.important, true);
        assert.ok(h.toasts[1].message.includes('[content_filtering]'));
        assert.equal(h.appendedStatus.length, 2);
        assert.equal(h.appendedStatus[1], h.toasts[1].message);
    });
}

test('API_POLICY_VIOLATION_PARTIAL defers bubble until realistic queue finishes draining', () => {
    const h = buildWebsocketStatusHarness('zh-CN');
    h.window._isProcessingRealisticQueue = true;
    h.window._assistantReplyQueue = [{ text: '后半句' }];

    h.runStatus({ code: 'API_POLICY_VIOLATION_PARTIAL', details: { finish_reason: 'content_filter' } }, 'req-partial');

    assert.equal(h.toasts.length, 1);
    assert.equal(h.toasts[0].duration, 8000);
    assert.equal(h.toasts[0].options.important, true);
    assert.equal(h.appendedStatus.length, 0, 'must wait for realistic queue to drain before appending bubble');

    h.window._isProcessingRealisticQueue = false;
    h.window._assistantReplyQueue = [];
    h.window.dispatchEvent({ type: 'neko-realistic-queue-idle' });

    assert.equal(h.appendedStatus.length, 1);
    assert.equal(h.appendedStatus[0], h.toasts[0].message);
});

test('API_POLICY_VIOLATION_PARTIAL timer skips stale version and waits for long queues past 30s', () => {
    // 1) Long queue (>30s): 30s timer sees active processing + matching version -> defers instead of premature append.
    const h = buildWebsocketStatusHarness('en');
    h.window._isProcessingRealisticQueue = true;
    h.window._assistantReplyQueue = [{ text: 'still playing after 30s' }];

    h.runStatus({ code: 'API_POLICY_VIOLATION_PARTIAL', details: { finish_reason: 'content_filter' } }, 'req-long');
    assert.equal(h.scheduledTimers.length, 1);
    assert.equal(h.appendedStatus.length, 0);

    // Fire 30s timer while queue is still draining: must re-arm 5s timer and still not append mid-queue.
    h.scheduledTimers[0].fn();
    assert.equal(h.appendedStatus.length, 0);
    assert.equal(h.scheduledTimers.length, 2);
    assert.equal(h.scheduledTimers[1].ms, 5000);

    // Once queue finishes draining, neko-realistic-queue-idle appends after final sentence.
    h.window._isProcessingRealisticQueue = false;
    h.window._assistantReplyQueue = [];
    h.window.dispatchEvent({ type: 'neko-realistic-queue-idle' });
    assert.equal(h.appendedStatus.length, 1);

    // 2) Stale version: if _assistantReplyVersion advanced while timer was pending, timer drops notice cleanly.
    const h2 = buildWebsocketStatusHarness('en');
    h2.window._isProcessingRealisticQueue = true;
    h2.window._assistantReplyQueue = [{ text: 'old session line' }];
    h2.runStatus({ code: 'API_POLICY_VIOLATION_PARTIAL', details: { finish_reason: 'content_filter' } }, 'req-old');
    h2.window._assistantReplyVersion += 1;
    h2.window._isProcessingRealisticQueue = false;
    h2.window._assistantReplyQueue = [];
    h2.scheduledTimers[0].fn();
    assert.equal(h2.appendedStatus.length, 0);
    assert.equal(h2.S._pendingPartialPolicyNotice, null);
});

test('turn abandoned clears pending partial policy notice for its request even when buffer has leftover text', () => {
    const h = buildWebsocketStatusHarness('zh-CN');
    h.window._assistantReplyBuffer = '半句残留';
    h.window._isProcessingRealisticQueue = false;

    h.runStatus({ code: 'API_POLICY_VIOLATION_PARTIAL', details: { finish_reason: 'content_filter' } }, 'req-abandoned');
    assert.ok(h.S._pendingPartialPolicyNotice);
    assert.equal(h.S._pendingPartialPolicyNotice.requestId, 'req-abandoned');
    assert.equal(h.scheduledTimers.length, 1);

    h.runTurnAbandoned('req-abandoned');
    assert.equal(h.S._pendingPartialPolicyNotice, null);
    assert.equal(h.scheduledTimers[0].cleared, true);
    assert.equal(h.appendedStatus.length, 0);

    // Firing the old timer (if somehow invoked) must stay a no-op.
    h.scheduledTimers[0].fn();
    assert.equal(h.appendedStatus.length, 0);
});

test('turn abandoned resolves owner from assistantTurnRequestId when status omits request_id and ignores other requests', () => {
    // 1) Real backend send_status omits request_id; owner is captured via assistant_response -> S.assistantTurnRequestId.
    const h = buildWebsocketStatusHarness('zh-CN');
    h.runAssistantChunkMeta({ requestId: 'req-new', isNewMessage: true });
    assert.equal(h.S.assistantTurnRequestId, 'req-new');
    // Subsequent chunk without request_id preserves the active turn's requestId.
    h.runAssistantChunkMeta({ requestId: undefined, isNewMessage: false });
    assert.equal(h.S.assistantTurnRequestId, 'req-new');
    h.window._assistantReplyBuffer = '半句残留';
    h.window._isProcessingRealisticQueue = false;

    h.runStatus({ code: 'API_POLICY_VIOLATION_PARTIAL', details: { finish_reason: 'content_filter' } }, undefined);
    assert.ok(h.S._pendingPartialPolicyNotice);
    assert.equal(h.S._pendingPartialPolicyNotice.requestId, 'req-new');

    // A stale turn abandoned for an older request (or missing request_id) must NOT clobber req-new's notice.
    h.runTurnAbandoned('req-old');
    assert.ok(h.S._pendingPartialPolicyNotice);
    assert.equal(h.S.assistantTurnRequestId, 'req-new');
    assert.equal(h.scheduledTimers[0].cleared, false);

    h.runTurnAbandoned(undefined);
    assert.ok(h.S._pendingPartialPolicyNotice);
    assert.equal(h.S.assistantTurnRequestId, 'req-new');
    assert.equal(h.scheduledTimers[0].cleared, false);

    // Matching turn abandoned clears both the pending notice and assistantTurnRequestId.
    h.runTurnAbandoned('req-new');
    assert.equal(h.S._pendingPartialPolicyNotice, null);
    assert.equal(h.S.assistantTurnRequestId, null);
    assert.equal(h.scheduledTimers[0].cleared, true);

    // 2) An unbound voice/proactive turn resets assistantTurnRequestId to null and is NOT cleared by a text turn abandoned.
    const hUnbound = buildWebsocketStatusHarness('en');
    hUnbound.runAssistantChunkMeta({ requestId: 'req-old', isNewMessage: true });
    assert.equal(hUnbound.S.assistantTurnRequestId, 'req-old');
    hUnbound.runAssistantChunkMeta({ requestId: null, isNewMessage: true });
    assert.equal(hUnbound.S.assistantTurnRequestId, null);
    hUnbound.window._assistantReplyBuffer = 'voice fragment';
    hUnbound.window._isProcessingRealisticQueue = false;

    hUnbound.runStatus({ code: 'API_POLICY_VIOLATION_PARTIAL', details: { finish_reason: 'content_filter' } }, undefined);
    assert.ok(hUnbound.S._pendingPartialPolicyNotice);
    assert.equal(hUnbound.S._pendingPartialPolicyNotice.requestId, '');

    hUnbound.runTurnAbandoned('req-old');
    assert.ok(hUnbound.S._pendingPartialPolicyNotice);
    assert.equal(hUnbound.scheduledTimers[0].cleared, false);
});

test('API_POLICY_VIOLATION_PARTIAL 30s timer waits while buffer holds un-flushed fragment and appends only after turn-end flush', () => {
    const h = buildWebsocketStatusHarness('en');
    h.window._assistantReplyBuffer = 'trailing fragment without punctuation';
    h.window._isProcessingRealisticQueue = false;

    h.runStatus({ code: 'API_POLICY_VIOLATION_PARTIAL', details: { finish_reason: 'content_filter' } }, 'req-frag');
    assert.equal(h.toasts.length, 1);
    assert.equal(h.toasts[0].options.important, true);
    assert.ok(h.S._pendingPartialPolicyNotice);
    assert.equal(h.scheduledTimers.length, 1);
    assert.deepEqual(h.outputTimeline, []);

    // Even after 30s with idle queue, do not inject notice before buffered fragment flushes.
    h.scheduledTimers[0].fn();
    assert.deepEqual(h.outputTimeline, []);
    assert.equal(h.appendedStatus.length, 0);
    assert.equal(h.scheduledTimers.length, 2);
    assert.equal(h.scheduledTimers[1].ms, 5000);
    assert.ok(h.S._pendingPartialPolicyNotice);

    // Delayed turn-end flush emits the buffered fragment first, then appends the policy notice strictly after it.
    h.flushRealisticBufferOnTurnEnd();
    assert.equal(h.S._pendingPartialPolicyNotice, null);
    assert.equal(h.scheduledTimers[1].cleared, true);
    assert.deepEqual(h.outputTimeline, [
        'trailing fragment without punctuation',
        h.toasts[0].message,
    ]);
});

test('the notice mark agrees with the translated text, legacy plain strings included', () => {
    const start = i18nSource.indexOf('    function looksLikeApiKeyRejected(');
    const end = i18nSource.indexOf('\n})();', start);
    const ctx = { window: {}, i18next: { t: (key) => key } };
    vm.runInNewContext(`${i18nSource.slice(start, end)}\nglobalThis.__kind = statusMessageKind;`, ctx);
    const kind = ctx.__kind;
    assert.equal(kind({ code: 'API_KEY_REJECTED' }), 'error');
    assert.equal(kind(JSON.stringify({ code: 'LLM_RETRY', details: {} })), 'warn');
    assert.equal(kind({ code: 'LIVE_PLAINTEXT_CONNECTION' }), 'warn');
    // translateStatusMessage turns these into "key rejected" too.
    assert.equal(kind('invalid api key'), 'error');
    assert.equal(kind({ code: 'TEXT_GEN_ERROR', details: { error: 'Incorrect API key provided' } }), 'error');
    // Ordinary words and ordinary codes keep the plain paw.
    assert.equal(kind('已切换到小葵'), undefined);
    assert.equal(kind({ code: 'RELOAD_PAGE' }), undefined);
    assert.equal(kind(undefined), undefined);
});
