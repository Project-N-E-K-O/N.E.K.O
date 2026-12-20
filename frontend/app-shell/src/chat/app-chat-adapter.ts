/**
 * app-chat-adapter.ts — React-first chat adapter & AssistantTurnPipeline
 *
 * Loaded AFTER app-music-dispatch.js. Owns the single authoritative AssistantTurnPipeline
 * state machine for assistant streaming turns, exposes bidirectional
 * Object.defineProperty shims for all 16 external legacy streaming globals
 * (returning live array references so in-place .push() callers stay intact),
 * and routes all chat message rendering directly to the React chat host API.
 */
import type {
    AdapterWindow, AppChat, AppendOptions, AssistantTurnPipeline, BeginOptions, BubbleOptions,
    CaptionEvent, CaptionOptions, CaptionPart, CaptionPause, CaptionSegment, ChatBlocksPayload, ChatMessage,
    CompactCaption, DrainOptions, DrainPromise, DrainResult, DrainWaiter, GameWindowDetail,
    HtmlCard, IngestOptions, LegacyTurnFields, MessageBlock, MessageStatus, MessageTarget,
    MessageUpdateOptions, NoticePart, OutcomeFrame, OutcomeReceipt, PendingOutcome, PowerDetailRef,
    PreparedOutcomes, QueuedMessage, QueueItem, ReactMessageHost, Role, StickerMessage,
    SwitchSnapshot, TailPlacement, TaskOutcome, TrackedBubble, TurnEvent, TurnListener,
    TurnOptions, TurnSnapshot, TurnStartDetail, TurnState, UiNotice, UserMessage, VisitLine,
} from './adapter-contracts';

declare const window: AdapterWindow;

type MaybeHost = ReactMessageHost | null;
type Profile = Record<string, unknown>;

export function init(): void {
    'use strict';

    // ======================== 标记 adapter 激活 ========================

    window._chatAdapterActive = true;

    // ======================== 依赖 ========================

    var S = window.appState;

    function getHost(): MaybeHost {
        return window.reactChatWindowHost || null;
    }

    // ======================== AssistantTurnPipeline 单一状态源 ========================

    const _state: TurnState = {
        // 16 个对外兼容的流式全局状态槽（保留加载前已挂在 window 上的初始值）。
        // 队列和版本号在加载前也可能被旧版桌面壳按旧名写过，新名没有值时取旧名的。
        queue: Array.isArray(window._assistantReplyQueue)
            ? window._assistantReplyQueue
            : (Array.isArray(window._realisticGeminiQueue) ? window._realisticGeminiQueue : []),
        version: typeof window._assistantReplyVersion === 'number' && !isNaN(window._assistantReplyVersion)
            ? window._assistantReplyVersion
            : (typeof window._realisticGeminiVersion === 'number' && !isNaN(window._realisticGeminiVersion)
                ? window._realisticGeminiVersion
                : 0),
        processingOwner: window._realisticProcessingOwner || null,
        isProcessingQueue: Boolean(window._isProcessingRealisticQueue),
        buffer: typeof window._assistantReplyBuffer === 'string' ? window._assistantReplyBuffer : '',
        fullText: typeof window._assistantTurnFullText === 'string' ? window._assistantTurnFullText : '',
        endSealed: Boolean(window._assistantTurnEndSealed),
        activeBubble: window.currentAssistantMessage || null,
        turnBubbles: Array.isArray(window.currentTurnAssistantBubbles) ? window.currentTurnAssistantBubbles : [],
        turnAttachments: Array.isArray(window.currentTurnAssistantAttachments) ? window.currentTurnAssistantAttachments : [],
        pendingMusicCommand: typeof window._pendingMusicCommand === 'string' ? window._pendingMusicCommand : '',
        isStructured: Boolean(window._turnIsStructured),
        structuredStreaming: Boolean(window._structuredAssistantStreaming),
        spokenText: typeof window._assistantTurnSpokenText === 'string' ? window._assistantTurnSpokenText : '',
        spokenSplit: Boolean(window._assistantTurnSpokenSplit),
        turnId: window._nekoAssistantTurnId ? String(window._nekoAssistantTurnId) : null,

        // 内部节流、字幕分段与轮次元数据
        lastBubbleTime: typeof window._lastBubbleTime === 'number' && !isNaN(window._lastBubbleTime)
            ? window._lastBubbleTime
            : 0,
        spokenAwaitingBubble: Boolean(window._assistantTurnSpokenAwaitingBubble),
        captionSegmentTurnId: typeof window._nekoCompactCaptionSegmentTurnId === 'string'
            ? window._nekoCompactCaptionSegmentTurnId
            : '',
        captionSegmentSeq: typeof window._nekoCompactCaptionSegmentSeq === 'number' && !isNaN(window._nekoCompactCaptionSegmentSeq)
            ? window._nekoCompactCaptionSegmentSeq
            : 0,
        captionSegmentId: typeof window._nekoCompactCaptionSegmentId === 'string'
            ? window._nekoCompactCaptionSegmentId
            : '',
        captionSegmentsTurnId: '',
        captionSegments: [],
        requestId: null,
        turnVersionFresh: false,
        syncFlushTokens: [],
        resetEpoch: 0
    };

    const _subscribers: TurnListener[] = [];
    let _drainWaiters: DrainWaiter[] = [];
    const _legacyGlobalWriteCounts: Partial<Record<keyof LegacyTurnFields, number>> = {};
    var _turnSeq = 0;
    var _syncFlushSeq = 0;
    let _suspendedSwitchSnapshot: SwitchSnapshot | null = null;
    // Minigame caption revocation tracking (survives switch pipeline resets so a
    // failed switch rollback never re-publishes a mirrored minigame caption whose
    // game window closed between snapshot capture and rollback).
    var _activeTurnGameSessionTurnId = '';
    var _activeTurnGameSessionId = '';
    var _activeOpenGameSessionId = '';
    const _closedGameSessionIds: Record<string, boolean> = Object.create(null);
    const _revokedGameCaptionTurnIds: Record<string, boolean> = Object.create(null);
    var _gameCaptionRevocationEpoch = 0;

    function _arraysMatchSnapshotRefs(val: readonly unknown[], savedList: readonly unknown[]) {
        if (!Array.isArray(val) || !Array.isArray(savedList) || val.length === 0 || savedList.length === 0) {
            return false;
        }
        if (val.length !== savedList.length) return false;
        for (var i = 0; i < savedList.length; i++) {
            if (val[i] !== savedList[i]) return false;
        }
        return true;
    }

    function _maybeRestoreSuspendedSwitchTurnId(matchedSnapshotField: boolean) {
        if (!_suspendedSwitchSnapshot || _state.turnId || !matchedSnapshotField) return false;
        var appState = window.appState;
        var activeAppTurnId = (appState && appState.assistantTurnId)
            ? String(appState.assistantTurnId).trim()
            : '';
        // app-character.js runs emitAssistantSpeechCancel('character_switch')
        // (which sets appState.assistantTurnId = null) BEFORE calling
        // _resetReactChatSwitchState(). Only restore when the write matches the
        // pre-switch rollback snapshot and no different non-empty turn is active.
        if (activeAppTurnId && activeAppTurnId !== _suspendedSwitchSnapshot.turnId) {
            _suspendedSwitchSnapshot = null;
            return false;
        }
        _state.turnId = _suspendedSwitchSnapshot.turnId;
        if (!_state.captionSegmentTurnId && _suspendedSwitchSnapshot.captionSegmentTurnId) {
            _state.captionSegmentTurnId = _suspendedSwitchSnapshot.captionSegmentTurnId;
        }
        if (!_state.captionSegmentSeq && _suspendedSwitchSnapshot.captionSegmentSeq) {
            _state.captionSegmentSeq = _suspendedSwitchSnapshot.captionSegmentSeq;
        }
        if (!_state.captionSegmentId && _suspendedSwitchSnapshot.captionSegmentId) {
            _state.captionSegmentId = _suspendedSwitchSnapshot.captionSegmentId;
        }
        if (!_state.spokenAwaitingBubble && _suspendedSwitchSnapshot.spokenAwaitingBubble) {
            _state.spokenAwaitingBubble = true;
        }
        _suspendedSwitchSnapshot = null;
        return true;
    }

    function _hasActiveSyncFlush() {
        return Array.isArray(_state.syncFlushTokens) && _state.syncFlushTokens.length > 0;
    }

    function _isQueueDrained() {
        return !_state.isProcessingQueue && _state.queue.length === 0 && !_hasActiveSyncFlush();
    }

    function _derivePhase(): TurnSnapshot['phase'] {
        if (_state.isProcessingQueue || _state.queue.length > 0 || _hasActiveSyncFlush()) {
            return _state.endSealed ? 'draining' : 'streaming';
        }
        if (_state.endSealed) {
            return 'sealed';
        }
        if (_state.spokenAwaitingBubble) {
            return 'awaiting-bubble';
        }
        if (_state.activeBubble || _state.fullText || _state.buffer || _state.spokenText) {
            return 'streaming';
        }
        if (_state.turnId || _state.requestId) {
            return 'awaiting-bubble';
        }
        return 'idle';
    }

    function isInFlight() {
        if (_state.isProcessingQueue || _state.queue.length > 0 || _hasActiveSyncFlush()) return true;
        if (_state.buffer && _state.buffer.trim().length > 0) return true;
        if (!_state.endSealed && (
            Boolean(_state.activeBubble)
            || Boolean(_state.fullText)
            || _state.spokenAwaitingBubble
            || Boolean(_state.turnId)
            || Boolean(_state.requestId)
        )) {
            return true;
        }
        return false;
    }

    function getSnapshot(): TurnSnapshot {
        var activeBubbleId = (
            _state.activeBubble
            && _state.activeBubble.dataset
            && _state.activeBubble.dataset.reactChatMessageId
        ) ? String(_state.activeBubble.dataset.reactChatMessageId) : null;
        const turnBubbleIds: string[] = [];
        for (var i = 0; i < _state.turnBubbles.length; i++) {
            var b = _state.turnBubbles[i];
            var bid = b && b.dataset && b.dataset.reactChatMessageId
                ? String(b.dataset.reactChatMessageId)
                : null;
            if (bid) turnBubbleIds.push(bid);
        }
        return {
            turnId: _state.turnId,
            phase: _derivePhase(),
            requestId: _state.requestId,
            queueLength: _state.queue.length,
            isProcessingQueue: _state.isProcessingQueue,
            isStructured: _state.isStructured,
            structuredStreaming: _state.structuredStreaming,
            fullText: _state.fullText,
            spokenText: _state.spokenText,
            spokenSplit: _state.spokenSplit,
            buffer: _state.buffer,
            pendingMusicCommand: _state.pendingMusicCommand,
            endSealed: _state.endSealed,
            activeBubbleId: activeBubbleId,
            turnBubbleIds: turnBubbleIds,
            turnAttachments: _state.turnAttachments.slice(),
            version: _state.version,
            inFlight: isInFlight()
        };
    }

    function subscribe(listener: TurnListener) {
        if (typeof listener !== 'function') {
            return function () {};
        }
        _subscribers.push(listener);
        var active = true;
        return function unsubscribe() {
            if (!active) return;
            active = false;
            var idx = _subscribers.indexOf(listener);
            if (idx >= 0) _subscribers.splice(idx, 1);
        };
    }

    function _notifySubscribers(event: TurnEvent) {
        if (_subscribers.length === 0) return;
        var snap = getSnapshot();
        var list = _subscribers.slice();
        for (var i = 0; i < list.length; i++) {
            try {
                list[i](snap, event);
            } catch (error) {
                console.warn('[AssistantTurnPipeline] subscriber failed', error);
            }
        }
    }

    function _resolveDrainWaiters(result: DrainResult, predicate?: (waiter: DrainWaiter) => boolean) {
        if (_drainWaiters.length === 0) return;
        const remaining: DrainWaiter[] = [];
        const toResolve: DrainWaiter[] = [];
        for (var i = 0; i < _drainWaiters.length; i++) {
            var waiter = _drainWaiters[i];
            if (!predicate || predicate(waiter)) {
                toResolve.push(waiter);
            } else {
                remaining.push(waiter);
            }
        }
        _drainWaiters = remaining;
        for (var j = 0; j < toResolve.length; j++) {
            try {
                toResolve[j].settle(result);
            } catch (_) {}
        }
    }

    function _maybeResolveDrainedWaiters() {
        if (!_isQueueDrained()) return;
        var currentVersion = _state.version;
        var currentTurnId = _state.turnId;
        _resolveDrainWaiters(
            { drained: true, cancelled: false },
            function (waiter) {
                if (waiter.version !== currentVersion) return false;
                if (waiter.turnId && waiter.turnId !== currentTurnId) return false;
                return true;
            }
        );
    }

    function _cancelDrainWaiters(predicate?: (waiter: DrainWaiter) => boolean) {
        _resolveDrainWaiters({ drained: false, cancelled: true }, predicate);
    }

    function _attachNoopCancel(promise: Promise<DrainResult>): DrainPromise {
        return Object.assign(promise, { cancel() { return false; } });
    }

    function whenDrained(turnId?: string | DrainOptions | null, options?: DrainOptions): DrainPromise {
        var resolvedTurnIdArg = turnId;
        var resolvedOptions = options;
        if (turnId && typeof turnId === 'object') {
            resolvedOptions = turnId;
            resolvedTurnIdArg = resolvedOptions.turnId !== undefined ? resolvedOptions.turnId : null;
        }
        var signal = (resolvedOptions && resolvedOptions.signal) ? resolvedOptions.signal : null;
        if (signal && signal.aborted) {
            return _attachNoopCancel(Promise.resolve({ drained: false, cancelled: true }));
        }
        var requestedTurnId = (resolvedTurnIdArg !== undefined && resolvedTurnIdArg !== null && String(resolvedTurnIdArg).trim())
            ? String(resolvedTurnIdArg).trim()
            : null;
        if (requestedTurnId && _state.turnId !== requestedTurnId) {
            return _attachNoopCancel(Promise.resolve({ drained: false, cancelled: true }));
        }
        if (_isQueueDrained()) {
            return _attachNoopCancel(Promise.resolve({ drained: true, cancelled: false }));
        }
        var capturedVersion = _state.version;
        var cancelWaiter = function () { return false; };
        const promise = new Promise<DrainResult>(function (resolve) {
            var settled = false;
            let onAbort: (() => void) | null = null;
            const waiter: DrainWaiter = {
                turnId: requestedTurnId,
                version: capturedVersion,
                settle: function (result) {
                    if (settled) return false;
                    settled = true;
                    var idx = _drainWaiters.indexOf(waiter);
                    if (idx >= 0) _drainWaiters.splice(idx, 1);
                    if (signal && onAbort && typeof signal.removeEventListener === 'function') {
                        try {
                            signal.removeEventListener('abort', onAbort);
                        } catch (_) {}
                    }
                    onAbort = null;
                    resolve(result);
                    return true;
                }
            };
            cancelWaiter = function () {
                return waiter.settle({ drained: false, cancelled: true });
            };
            if (signal && typeof signal.addEventListener === 'function') {
                onAbort = function () {
                    cancelWaiter();
                };
                signal.addEventListener('abort', onAbort, { once: true });
            }
            _drainWaiters.push(waiter);
        });
        return Object.assign(promise, { cancel: cancelWaiter });
    }

    function _recordLegacyGlobalWrite(propName: keyof LegacyTurnFields) {
        _legacyGlobalWriteCounts[propName] = (_legacyGlobalWriteCounts[propName] || 0) + 1;
        if (window.__NEKO_PIPELINE_DEV_WARN__ === true) {
            console.warn(
                '[AssistantTurnPipeline] legacy global write:',
                propName,
                '(count=' + _legacyGlobalWriteCounts[propName] + ')'
            );
        }
    }

    function _defineLegacyGlobalShim<K extends keyof LegacyTurnFields>(
        propName: K, getter: () => LegacyTurnFields[K], setter: (value: LegacyTurnFields[K]) => void,
    ) {
        var existingDesc = Object.getOwnPropertyDescriptor(window, propName);
        if (existingDesc && existingDesc.configurable === false) {
            return;
        }
        Object.defineProperty(window, propName, {
            configurable: false,
            enumerable: true,
            get: getter,
            set: setter
        });
    }

    // 安装全部 16 个外部流式全局双向透传 shim（数组 getter 严禁返回 .slice() 副本，
    // 必须返回 Pipeline 内部活数组引用以兼容 app-websocket.js:1984 / app-proactive.js:2269 的原地 .push()）。
    _defineLegacyGlobalShim(
        '_assistantReplyQueue',
        function () { return _state.queue; },
        function (val) {
            _recordLegacyGlobalWrite('_assistantReplyQueue');
            _state.queue = Array.isArray(val) ? val : [];
            _maybeResolveDrainedWaiters();
            _notifySubscribers({ type: 'legacy-write', field: '_assistantReplyQueue' });
        }
    );
    _defineLegacyGlobalShim(
        '_assistantReplyVersion',
        function () { return _state.version; },
        function (val) {
            _recordLegacyGlobalWrite('_assistantReplyVersion');
            var prev = _state.version;
            var next = typeof val === 'number' && !isNaN(val) ? val : (Number(val) || 0);
            _state.version = next;
            if (next !== prev) {
                _state.turnVersionFresh = false;
                _cancelDrainWaiters(function (w) { return w.version !== next; });
                _notifySubscribers({ type: 'legacy-write', field: '_assistantReplyVersion' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_realisticProcessingOwner',
        function () { return _state.processingOwner; },
        function (val) {
            _recordLegacyGlobalWrite('_realisticProcessingOwner');
            var prev = _state.processingOwner;
            _state.processingOwner = val == null ? null : val;
            _maybeResolveDrainedWaiters();
            if (_state.processingOwner !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_realisticProcessingOwner' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_isProcessingRealisticQueue',
        function () { return _state.isProcessingQueue; },
        function (val) {
            _recordLegacyGlobalWrite('_isProcessingRealisticQueue');
            var prev = _state.isProcessingQueue;
            _state.isProcessingQueue = Boolean(val);
            _maybeResolveDrainedWaiters();
            if (_state.isProcessingQueue !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_isProcessingRealisticQueue' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_assistantReplyBuffer',
        function () { return _state.buffer; },
        function (val) {
            _recordLegacyGlobalWrite('_assistantReplyBuffer');
            var prev = _state.buffer;
            _state.buffer = val == null ? '' : String(val);
            if (_state.buffer !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_assistantReplyBuffer' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_assistantTurnFullText',
        function () { return _state.fullText; },
        function (val) {
            _recordLegacyGlobalWrite('_assistantTurnFullText');
            var prev = _state.fullText;
            _state.fullText = val == null ? '' : String(val);
            if (_suspendedSwitchSnapshot
                && _suspendedSwitchSnapshot.fullText
                && _state.fullText === _suspendedSwitchSnapshot.fullText) {
                _maybeRestoreSuspendedSwitchTurnId(true);
            }
            if (_state.fullText !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_assistantTurnFullText' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_assistantTurnEndSealed',
        function () { return _state.endSealed; },
        function (val) {
            _recordLegacyGlobalWrite('_assistantTurnEndSealed');
            var prev = _state.endSealed;
            _state.endSealed = Boolean(val);
            if (_state.endSealed !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_assistantTurnEndSealed' });
            }
        }
    );
    _defineLegacyGlobalShim(
        'currentAssistantMessage',
        function () { return _state.activeBubble; },
        function (val) {
            _recordLegacyGlobalWrite('currentAssistantMessage');
            var prev = _state.activeBubble;
            _state.activeBubble = val || null;
            if (_suspendedSwitchSnapshot
                && _suspendedSwitchSnapshot.activeBubble
                && _state.activeBubble === _suspendedSwitchSnapshot.activeBubble) {
                _maybeRestoreSuspendedSwitchTurnId(true);
            }
            if (_state.activeBubble !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: 'currentAssistantMessage' });
            }
        }
    );
    _defineLegacyGlobalShim(
        'currentTurnAssistantBubbles',
        function () { return _state.turnBubbles; },
        function (val) {
            _recordLegacyGlobalWrite('currentTurnAssistantBubbles');
            _state.turnBubbles = Array.isArray(val) ? val : [];
            if (_suspendedSwitchSnapshot
                && _arraysMatchSnapshotRefs(_state.turnBubbles, _suspendedSwitchSnapshot.turnBubbles)) {
                _maybeRestoreSuspendedSwitchTurnId(true);
            }
            _notifySubscribers({ type: 'legacy-write', field: 'currentTurnAssistantBubbles' });
        }
    );
    _defineLegacyGlobalShim(
        'currentTurnAssistantAttachments',
        function () { return _state.turnAttachments; },
        function (val) {
            _recordLegacyGlobalWrite('currentTurnAssistantAttachments');
            _state.turnAttachments = Array.isArray(val) ? val : [];
            if (_suspendedSwitchSnapshot
                && _arraysMatchSnapshotRefs(_state.turnAttachments, _suspendedSwitchSnapshot.turnAttachments)) {
                _maybeRestoreSuspendedSwitchTurnId(true);
            }
            _notifySubscribers({ type: 'legacy-write', field: 'currentTurnAssistantAttachments' });
        }
    );
    _defineLegacyGlobalShim(
        '_pendingMusicCommand',
        function () { return _state.pendingMusicCommand; },
        function (val) {
            _recordLegacyGlobalWrite('_pendingMusicCommand');
            var prev = _state.pendingMusicCommand;
            _state.pendingMusicCommand = val == null ? '' : String(val);
            if (_state.pendingMusicCommand !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_pendingMusicCommand' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_turnIsStructured',
        function () { return _state.isStructured; },
        function (val) {
            _recordLegacyGlobalWrite('_turnIsStructured');
            var prev = _state.isStructured;
            _state.isStructured = Boolean(val);
            if (_state.isStructured !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_turnIsStructured' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_structuredAssistantStreaming',
        function () { return _state.structuredStreaming; },
        function (val) {
            _recordLegacyGlobalWrite('_structuredAssistantStreaming');
            var prev = _state.structuredStreaming;
            _state.structuredStreaming = Boolean(val);
            if (_state.structuredStreaming !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_structuredAssistantStreaming' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_assistantTurnSpokenText',
        function () { return _state.spokenText; },
        function (val) {
            _recordLegacyGlobalWrite('_assistantTurnSpokenText');
            var prev = _state.spokenText;
            _state.spokenText = val == null ? '' : String(val);
            if (_suspendedSwitchSnapshot
                && _suspendedSwitchSnapshot.spokenText
                && _state.spokenText === _suspendedSwitchSnapshot.spokenText) {
                _maybeRestoreSuspendedSwitchTurnId(true);
            }
            if (_state.spokenText !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_assistantTurnSpokenText' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_assistantTurnSpokenSplit',
        function () { return _state.spokenSplit; },
        function (val) {
            _recordLegacyGlobalWrite('_assistantTurnSpokenSplit');
            var prev = _state.spokenSplit;
            _state.spokenSplit = Boolean(val);
            if (_state.spokenSplit !== prev) {
                _notifySubscribers({ type: 'legacy-write', field: '_assistantTurnSpokenSplit' });
            }
        }
    );
    _defineLegacyGlobalShim(
        '_nekoAssistantTurnId',
        function () { return _state.turnId; },
        function (val) {
            _recordLegacyGlobalWrite('_nekoAssistantTurnId');
            var prev = _state.turnId;
            var next = val ? String(val) : null;
            _suspendedSwitchSnapshot = null;
            _state.turnId = next;
            if (next !== prev) {
                _cancelDrainWaiters(function (w) {
                    return Boolean(w.turnId && w.turnId !== next);
                });
                _notifySubscribers({ type: 'legacy-write', field: '_nekoAssistantTurnId' });
            }
        }
    );

    // 内部辅助节流与字幕分段状态的兼容 shim，确保测试或旧路径直接写入时仍走单一真相源
    _defineLegacyGlobalShim(
        '_lastBubbleTime',
        function () { return _state.lastBubbleTime; },
        function (val) {
            _state.lastBubbleTime = typeof val === 'number' && !isNaN(val) ? val : (Number(val) || 0);
        }
    );
    _defineLegacyGlobalShim(
        '_assistantTurnSpokenAwaitingBubble',
        function () { return _state.spokenAwaitingBubble; },
        function (val) {
            _state.spokenAwaitingBubble = Boolean(val);
        }
    );
    _defineLegacyGlobalShim(
        '_nekoCompactCaptionSegmentTurnId',
        function () { return _state.captionSegmentTurnId; },
        function (val) {
            _state.captionSegmentTurnId = val == null ? '' : String(val);
        }
    );
    _defineLegacyGlobalShim(
        '_nekoCompactCaptionSegmentSeq',
        function () { return _state.captionSegmentSeq; },
        function (val) {
            _state.captionSegmentSeq = typeof val === 'number' && !isNaN(val) ? val : (Number(val) || 0);
        }
    );
    _defineLegacyGlobalShim(
        '_nekoCompactCaptionSegmentId',
        function () { return _state.captionSegmentId; },
        function (val) {
            _state.captionSegmentId = val == null ? '' : String(val);
        }
    );

    // 旧版桌面壳（lanlan_frd）的 preload 按旧名读队列、把队列整个换成 []、给版本号自增，
    // 也会调用旧名的 createGeminiBubble。旧名做成存取器，读写都转到新名，所以上面新名
    // 的 shim（写入计数、通知订阅者、取消 drain 等待）对旧名的写法同样生效。
    // 旧版桌面壳在读，下一个桌面版本发出后删。
    // 调用处把旧名写成 defineProperty 的字面量参数，desktop-contract.test.ts 据此认出页面发布了它。
    function _desktopShellLegacyAlias(oldName: string, newName: string): PropertyDescriptor | null {
        var existingDesc = Object.getOwnPropertyDescriptor(window, oldName);
        if (existingDesc && existingDesc.configurable === false) {
            return null;
        }
        var target = window as unknown as Record<string, unknown>;
        return {
            configurable: false,
            enumerable: false,
            get: function () { return target[newName]; },
            set: function (val: unknown) { target[newName] = val; }
        };
    }
    var _queueAlias = _desktopShellLegacyAlias('_realisticGeminiQueue', '_assistantReplyQueue');
    if (_queueAlias) Object.defineProperty(window, '_realisticGeminiQueue', _queueAlias);
    var _versionAlias = _desktopShellLegacyAlias('_realisticGeminiVersion', '_assistantReplyVersion');
    if (_versionAlias) Object.defineProperty(window, '_realisticGeminiVersion', _versionAlias);

    // ======================== 工具函数与首次对话成就（原 app-chat.js 合并） ========================

    var _reactMessageSeq = 0;
    let _userDisplayNamePromise: Promise<string> | null = null;
    var _isFirstUserInput = true;
    var _isFirstAIResponse = true;
    var _firstDialogueUnlockPending = false;
    var _firstDialogueUnlockInFlight = false;
    var _firstDialogueUnlocked = false;
    var MASTER_NICKNAME_KEYS = ['昵称', '暱稱', 'Nickname', 'ニックネーム', '닉네임', 'Прозвище', 'Apodo', 'Apelido'];

    function getCurrentTimeString() {
        return new Date().toLocaleTimeString('en-US', {
            hour12: false,
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit'
        });
    }

    function sanitizeDisplayName(value: unknown) {
        if (value == null) return '';
        return String(value).trim();
    }

    function getProfileNickname(profile: Profile) {
        if (!profile || typeof profile !== 'object') return '';
        for (var i = 0; i < MASTER_NICKNAME_KEYS.length; i += 1) {
            var val = sanitizeDisplayName(profile[MASTER_NICKNAME_KEYS[i]]);
            if (val) return val;
        }
        var keys = Object.keys(profile);
        const folded: Record<string, string> = {};
        for (var j = 0; j < keys.length; j += 1) {
            var rawKey = keys[j];
            var foldedKey = String(rawKey).toLowerCase();
            var candidate = sanitizeDisplayName(profile[rawKey]);
            if (candidate && !Object.prototype.hasOwnProperty.call(folded, foldedKey)) {
                folded[foldedKey] = candidate;
            }
        }
        for (var m = 0; m < MASTER_NICKNAME_KEYS.length; m += 1) {
            var targetKey = MASTER_NICKNAME_KEYS[m].toLowerCase();
            if (Object.prototype.hasOwnProperty.call(folded, targetKey)) {
                return folded[targetKey];
            }
        }
        return '';
    }

    function resolveMasterDisplayNameFromProfile(masterProfile: Profile) {
        if (!masterProfile || typeof masterProfile !== 'object') return '';
        var nickname = getProfileNickname(masterProfile);
        if (nickname) {
            var firstNickname = nickname.split(',')[0].split('，')[0].trim();
            if (firstNickname) return firstNickname;
        }
        return sanitizeDisplayName(masterProfile['档案名']);
    }

    async function ensureUserDisplayName() {
        if (getCurrentUserName() !== 'You') {
            return getCurrentUserName();
        }
        if (_userDisplayNamePromise) {
            return _userDisplayNamePromise;
        }
        _userDisplayNamePromise = (async function () {
            try {
                var response = await fetch('/api/characters', {
                    credentials: 'same-origin'
                });
                if (!response.ok) {
                    throw new Error('HTTP ' + response.status);
                }
                const data: Record<string, Profile> = await response.json();
                var masterProfile = data && data['主人'];
                var displayName = resolveMasterDisplayNameFromProfile(masterProfile);
                var profileName = masterProfile && sanitizeDisplayName(masterProfile['档案名']);
                var nickname = masterProfile && getProfileNickname(masterProfile);

                if (displayName) {
                    window.master_display_name = displayName;
                    window.master_name = profileName || displayName;
                    window.master_profile_name = profileName || '';
                    window.master_nickname = nickname || '';
                    window.lanlan_config = window.lanlan_config || {};
                    window.lanlan_config.master_display_name = displayName;
                    window.lanlan_config.master_name = profileName || displayName;
                    window.lanlan_config.master_profile_name = profileName || '';
                    window.lanlan_config.master_nickname = nickname || '';
                }
                return displayName || getCurrentUserName();
            } catch (error) {
                console.warn('[Chat] ensureUserDisplayName failed:', error);
                return getCurrentUserName();
            } finally {
                _userDisplayNamePromise = null;
            }
        })();
        return _userDisplayNamePromise;
    }

    /**
     * 检查并解锁首次对话成就。
     * 只由 AI 可见回复路径触发；用户输入路径只负责标记 _isFirstUserInput。
     */
    async function checkAndUnlockFirstDialogueAchievement() {
        if (_isFirstUserInput || _firstDialogueUnlockInFlight || _firstDialogueUnlocked) return;

        if (!window.unlockAchievement) {
            if (!_firstDialogueUnlockPending) {
                _firstDialogueUnlockPending = true;
                var retryAttempts = 0;
                var maxRetryAttempts = 10;
                var retryDelayMs = 500;
                var slowRetryDelayMs = 5000;
                setTimeout(function retryFirstDialogueUnlock() {
                    if (!_firstDialogueUnlockPending || _firstDialogueUnlocked) {
                        _firstDialogueUnlockPending = false;
                        return;
                    }
                    retryAttempts += 1;
                    if (!window.unlockAchievement) {
                        if (retryAttempts >= maxRetryAttempts) {
                            retryAttempts = 0;
                            console.warn('[Achievement] unlockAchievement not ready; continuing first dialogue retry at a slower interval');
                            setTimeout(retryFirstDialogueUnlock, slowRetryDelayMs);
                            return;
                        }
                        setTimeout(retryFirstDialogueUnlock, retryDelayMs);
                        return;
                    }
                    checkAndUnlockFirstDialogueAchievement();
                }, retryDelayMs);
            }
            return;
        }

        _firstDialogueUnlockPending = false;
        _firstDialogueUnlockInFlight = true;
        var firstDialogueUnlockMessage = (window.t && window.t('console.firstConversationUnlockAchievement')) || 'First conversation detected, unlocking achievement';
        console.log(firstDialogueUnlockMessage);
        try {
            await window.unlockAchievement('ACH_FIRST_DIALOGUE');
            _firstDialogueUnlocked = true;
        } catch (error) {
            var achievementUnlockErrorMessage = (window.t && window.t('console.achievementUnlockError')) || 'Achievement unlock error';
            console.error(achievementUnlockErrorMessage, error);
        } finally {
            _firstDialogueUnlockInFlight = false;
        }
    }

    function markAssistantVisibleResponse() {
        if (_firstDialogueUnlocked) return;
        if (_isFirstAIResponse) {
            _isFirstAIResponse = false;
            var aiFirstReplyDetectedMessage = (window.t && window.t('console.aiFirstReplyDetected')) || 'AI first reply detected';
            console.log(aiFirstReplyDetectedMessage);
        }
        checkAndUnlockFirstDialogueAchievement();
    }

    function markFirstUserInput() {
        if (_isFirstUserInput) {
            _isFirstUserInput = false;
        }
    }

    function isFirstUserInput() {
        return _isFirstUserInput;
    }

    function isFirstAIResponse() {
        return _isFirstAIResponse;
    }

    function getCurrentAssistantName() {
        return sanitizeDisplayName(
            window.__NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__
            || window.nekoWindowRole?.pinnedName
            || (window.lanlan_config && window.lanlan_config.lanlan_name)
            || window._currentCatgirl
            || window.currentCatgirl
        ) || 'Neko';
    }

    function getCurrentUserName() {
        var candidates = [
            window.master_display_name,
            window.lanlan_config && window.lanlan_config.master_display_name,
            window.master_nickname,
            window.lanlan_config && window.lanlan_config.master_nickname,
            window.master_name,
            window.lanlan_config && window.lanlan_config.master_name,
            window.currentUser && (window.currentUser.nickname || window.currentUser.display_name || window.currentUser.displayName || window.currentUser.username || window.currentUser.name),
            window.userProfile && (window.userProfile.nickname || window.userProfile.display_name || window.userProfile.displayName || window.userProfile.username || window.userProfile.name),
            window.appUser && (window.appUser.nickname || window.appUser.display_name || window.appUser.displayName || window.appUser.username || window.appUser.name),
            window.username, window.userName, window.displayName, window.nickname
        ];
        for (var i = 0; i < candidates.length; i++) {
            var r = sanitizeDisplayName(candidates[i]);
            if (r) return r;
        }
        try {
            var keys = ['nickname', 'displayName', 'userName', 'username'];
            for (var j = 0; j < keys.length; j++) {
                var s = sanitizeDisplayName(localStorage.getItem(keys[j]));
                if (s) return s;
            }
        } catch (_) {}
        return 'You';
    }

    function getRoleDisplayName(role: Role, fallbackAuthor?: string) {
        var r = sanitizeDisplayName(fallbackAuthor);
        if (r) return r;
        return role === 'user' ? getCurrentUserName() : getCurrentAssistantName();
    }

    function getAssistantAvatarUrl() {
        if (!window.appChatAvatar || typeof window.appChatAvatar.getCurrentAvatarDataUrl !== 'function') return '';
        return window.appChatAvatar.getCurrentAvatarDataUrl() || '';
    }

    function getAssistantAvatarLabel() {
        var name = getCurrentAssistantName();
        var first = Array.from(name || '')[0] || '';
        return first ? first.toUpperCase() : undefined;
    }

    function nextReactMessageId(prefix?: string) {
        _reactMessageSeq += 1;
        return (prefix || 'msg') + '-' + Date.now() + '-' + _reactMessageSeq;
    }

    function normalizeAssistantText(s?: string) {
        return (s || '').replace(/\r\n/g, '\n');
    }

    function getCurrentAssistantTurnId() {
        return _state.turnId ? String(_state.turnId) : '';
    }

    // 最近一次的字幕还没定：有一截说不准是不是代码、表格，或者只有代码、表格，还没有话
    let _undecidedCaption: { segmentId: string; text: string } | null = null;
    // 只有表格的一段在聊天条里没有字，她念它的工夫记到下一段开头：那一段的话等她念完再露
    let _unwritten = { table: 0, before: 0 };

    function beginCompactCaptionSegment() {
        var turnId = getCurrentAssistantTurnId();
        if (_state.captionSegmentTurnId === turnId) _settleCaption(false);
        _undecidedCaption = null;
        _unwritten = { table: 0, before: _state.captionSegmentTurnId === turnId ? _unwritten.before + _unwritten.table : 0 };
        if (_state.captionSegmentTurnId !== turnId) {
            _state.captionSegmentTurnId = turnId;
            _state.captionSegmentSeq = 0;
            _state.captionSegmentsTurnId = turnId;
            _state.captionSegments = [];
        }
        _state.captionSegmentSeq = (_state.captionSegmentSeq || 0) + 1;
        _state.captionSegmentId = (turnId || 'no-turn') + ':segment:' + _state.captionSegmentSeq;
        return _state.captionSegmentId;
    }

    // ======================== 虚拟引用（兼容 response_discarded 清理逻辑） ========================

    // The renderer understands exactly these, and the React message schema
    // validates against the same set — a block outside it is dropped by
    // validation and takes its whole message with it.
    var STRUCTURED_BLOCK_TYPES = ['text', 'image', 'sticker', 'link', 'status', 'buttons', 'html_card', 'task_outcome'];

    var TASK_OUTCOME_STATUSES: Record<string, TaskOutcome['status']> = {
        completed: 'completed',
        done: 'completed',
        failed: 'failed',
        blocked: 'blocked',
        cancelled: 'cancelled'
    };

    const POWER_DETAIL_TABS: Record<string, boolean> = {
        overview: true, trace: true, diff: true, plan: true, artifacts: true,
        familiars: true, activity: true, rules: true, notes: true, reviews: true, preferences: true
    };

    var SAFE_POWER_PLUGIN_ID_RE = /^(?!\.+$)(?!_)[A-Za-z0-9._-]{1,128}$/;

    function isObjectRecord(value: unknown): value is Record<string, unknown> {
        return typeof value === 'object' && value !== null;
    }

    function normalizePowerDetailRef(raw: unknown): PowerDetailRef | null {
        if (!isObjectRecord(raw)) return null;
        const page = raw.page === 'commission' || raw.page === 'familiar' || raw.page === 'plugin' ? raw.page : '';
        if (!page) return null;
        const out: PowerDetailRef = { page };
        if (typeof raw.commission === 'string' && raw.commission.trim()) out.commission = raw.commission.trim();
        if (typeof raw.familiar === 'string' && raw.familiar.trim()) out.familiar = raw.familiar.trim();
        if (typeof raw.plugin === 'string' && SAFE_POWER_PLUGIN_ID_RE.test(raw.plugin.trim())) {
            out.plugin = raw.plugin.trim();
        }
        if (page === 'plugin' && !out.plugin) return null;
        if (typeof raw.project === 'string' && raw.project.trim()) out.project = raw.project.trim();
        if (typeof raw.tab === 'string' && POWER_DETAIL_TABS[raw.tab]) out.tab = raw.tab;
        return out;
    }

    function normalizeUiNoticePart(raw: unknown, depth: number): NoticePart | null {
        if (depth > 8) return null;
        if (typeof raw === 'string') return raw;
        if (!isObjectRecord(raw) || Array.isArray(raw)) return null;
        const out: UiNotice = {};
        var hasField = false;
        if (typeof raw.key === 'string' && raw.key.trim()) {
            out.key = raw.key.trim();
            hasField = true;
        }
        if (typeof raw.fallback === 'string') {
            out.fallback = raw.fallback;
            hasField = true;
        }
        if (typeof raw.prefix_text === 'string') {
            out.prefix_text = raw.prefix_text;
            hasField = true;
        }
        if (raw.has_prefix === true) {
            out.has_prefix = true;
            hasField = true;
        }
        if (typeof raw.joiner === 'string') {
            out.joiner = raw.joiner;
            hasField = true;
        }
        if (Array.isArray(raw.parts)) {
            const parts: NoticePart[] = [];
            for (var i = 0; i < raw.parts.length; i++) {
                var child = normalizeUiNoticePart(raw.parts[i], depth + 1);
                if (child !== null) parts.push(child);
            }
            if (parts.length > 0) {
                out.parts = parts;
                hasField = true;
            }
        }
        const values = raw.params;
        if (isObjectRecord(values) && !Array.isArray(values)) {
            const params: NonNullable<UiNotice['params']> = {};
            var hasParam = false;
            Object.keys(values).forEach(function (k) {
                const v = values[k];
                if (v === null || v === undefined) return;
                if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
                    params[k] = v;
                    hasParam = true;
                } else if (typeof v === 'object' && !Array.isArray(v)) {
                    var nested = normalizeUiNoticePart(v, depth + 1);
                    if (nested !== null) {
                        params[k] = nested;
                        hasParam = true;
                    }
                }
            });
            if (hasParam) {
                out.params = params;
                hasField = true;
            }
        }
        return hasField ? out : null;
    }

    function normalizeTaskOutcomeBlock(raw: unknown): TaskOutcome | null {
        if (!isObjectRecord(raw) || raw.type !== 'task_outcome') return null;
        var commissionId = String(raw.commissionId || raw.commission_id || '').trim();
        var title = String(raw.title || '').trim();
        var status = TASK_OUTCOME_STATUSES[String(raw.status || '').trim()] || '';
        var detailRef = normalizePowerDetailRef(raw.detailRef || raw.detail_ref);
        if (!commissionId || !title || !status || !detailRef) return null;
        if (detailRef.page === 'commission' && !detailRef.commission) {
            detailRef.commission = commissionId;
        }

        const block: TaskOutcome = {
            type: 'task_outcome',
            commissionId: commissionId,
            status: status,
            title: title,
            detailRef: detailRef
        };

        if (isObjectRecord(raw.familiar)) {
            var famTitle = String(raw.familiar.title || '').trim();
            if (famTitle) {
                const fam: NonNullable<TaskOutcome['familiar']> = { title: famTitle };
                if (typeof raw.familiar.preset === 'string' && raw.familiar.preset.trim()) {
                    fam.preset = raw.familiar.preset.trim();
                }
                if (typeof raw.familiar.level === 'number' && Number.isInteger(raw.familiar.level) && raw.familiar.level >= 0) {
                    fam.level = raw.familiar.level;
                }
                if (typeof raw.familiar.leveled === 'boolean') {
                    fam.leveled = raw.familiar.leveled;
                }
                if (raw.familiar.reached === null || (typeof raw.familiar.reached === 'number' && Number.isInteger(raw.familiar.reached) && raw.familiar.reached > 0)) {
                    fam.reached = raw.familiar.reached;
                }
                block.familiar = fam;
            }
        }

        if (Array.isArray(raw.highlights)) {
            var highlights = raw.highlights
                .map(function (item) { return typeof item === 'string' ? item.trim() : ''; })
                .filter(Boolean)
                .slice(0, 3);
            if (highlights.length > 0) block.highlights = highlights;
        }

        var errorPreview = raw.errorPreview !== undefined ? raw.errorPreview : raw.error_preview;
        if (typeof errorPreview === 'string' && errorPreview.trim()) {
            block.errorPreview = errorPreview;
        }

        var rawUiNotice = raw.uiNotice !== undefined ? raw.uiNotice : raw.ui_notice;
        if (rawUiNotice && typeof rawUiNotice === 'object' && !Array.isArray(rawUiNotice)) {
            var normalizedUiNotice = normalizeUiNoticePart(rawUiNotice, 0);
            if (normalizedUiNotice) block.uiNotice = normalizedUiNotice;
        }

        if (Array.isArray(raw.artifacts)) {
            const artifacts: NonNullable<TaskOutcome['artifacts']> = [];
            for (var i = 0; i < raw.artifacts.length && artifacts.length < 4; i++) {
                var art = raw.artifacts[i];
                if (!art || typeof art !== 'object') continue;
                var artUrl = typeof art.url === 'string' ? art.url.trim() : '';
                if (!artUrl) continue;
                const normalizedArt: (typeof artifacts)[number] = { url: artUrl };
                if (typeof art.caption === 'string' && art.caption.trim()) normalizedArt.caption = art.caption.trim();
                if (typeof art.mime === 'string' && art.mime.trim()) normalizedArt.mime = art.mime.trim();
                artifacts.push(normalizedArt);
            }
            if (artifacts.length > 0) block.artifacts = artifacts;
        }

        return block;
    }

    function structuredBlocksFrom(list?: MessageBlock[]): MessageBlock[] {
        // Shared by both structured entry points. Checking only that `type` is
        // a string let '' and unknown values through, which routes the message
        // down the structured branch — skipping ordinary text handling — to
        // render nothing (CodeRabbit). Required fields are checked too, since a
        // block that survives here but fails the schema costs the message.
        if (!Array.isArray(list)) return [];
        const out: MessageBlock[] = [];
        for (var i = 0; i < list.length; i++) {
            var block = list[i];
            if (!block || typeof block !== 'object') continue;
            if (STRUCTURED_BLOCK_TYPES.indexOf(block.type) === -1) continue;
            if (block.type === 'image') {
                if (typeof block.url === 'string' && block.url.trim() !== '') {
                    out.push(Object.assign({}, block));
                }
                continue;
            }
            if (block.type === 'sticker') {
                if (typeof block.stickerId === 'string' && block.stickerId.trim() !== ''
                        && typeof block.url === 'string' && block.url.trim() !== '') {
                    out.push(Object.assign({}, block));
                }
                continue;
            }
            if (block.type === 'text') {
                if (typeof block.text === 'string') {
                    out.push(Object.assign({}, block));
                }
                continue;
            }
            if (block.type === 'task_outcome') {
                var normalizedOutcome = normalizeTaskOutcomeBlock(block);
                if (normalizedOutcome) out.push(normalizedOutcome);
                continue;
            }
            out.push(Object.assign({}, block));
        }
        return out;
    }

    function createVirtualBubbleRef(messageId: string): TrackedBubble {
        return {
            dataset: { reactChatMessageId: messageId },
            parentNode: null,
            isConnected: true,
            textContent: '',
            nodeType: 1
        };
    }

    // ======================== React 消息构建 ========================

    function buildMessage(id: string, role: Role, author: string, timeStr: string, text: string, status: MessageStatus): ChatMessage | null {
        var cleanText = String(text || '')
            .replace(/^\[\d{2}:\d{2}:\d{2}\]\s+[\u{1F380}\u{1F4AC}]\s*/u, '')
            .replace(/\[play_music:[^\]]*(\]|$)/g, '')
            .trim();
        if (!cleanText) return null;

        var avatarUrl = role === 'assistant' ? getAssistantAvatarUrl() : '';
        var resolvedAuthor = getRoleDisplayName(role, author);

        return {
            id: id,
            role: role,
            author: resolvedAuthor,
            time: timeStr || getCurrentTimeString(),
            createdAt: Date.now(),
            turnId: role === 'assistant' && _state.turnId ? String(_state.turnId) : undefined,
            avatarLabel: resolvedAuthor ? String(resolvedAuthor).trim().slice(0, 1).toUpperCase() : undefined,
            avatarUrl: avatarUrl || undefined,
            blocks: [{ type: 'text', text: cleanText }],
            status: status
        };
    }

    function _syncCompactCaptionToHost(caption: CompactCaption | null) {
        var host = getHost();
        if (host && typeof host.setCompactCaption === 'function') {
            try {
                host.setCompactCaption(caption);
                return true;
            } catch (_) {}
        }
        return false;
    }

    function _cloneCompactCaptionSlice(caption: Partial<CompactCaption> | null): CompactCaption | null {
        if (!caption || typeof caption !== 'object') return null;
        var turnId = caption.turnId ? String(caption.turnId) : '';
        if (!turnId) return null;
        const clonedSegments: CaptionSegment[] = [];
        if (Array.isArray(caption.segments)) {
            for (var i = 0; i < caption.segments.length; i += 1) {
                var seg = caption.segments[i];
                var segText = seg && typeof seg.text === 'string' ? seg.text.replace(/\s+/g, ' ').trim() : '';
                if (!segText) continue;
                clonedSegments.push({
                    segmentId: seg && seg.segmentId ? String(seg.segmentId) : ('segment-' + i),
                    text: segText,
                    pauses: seg.pauses
                });
            }
        }
        var text = typeof caption.text === 'string' ? caption.text.replace(/\s+/g, ' ').trim() : '';
        if (!text && clonedSegments.length > 0) {
            text = clonedSegments.map(function (s) { return s.text; }).join(' ');
        }
        if (!text && clonedSegments.length === 0) return null;
        var lastSeg = clonedSegments.length > 0 ? clonedSegments[clonedSegments.length - 1] : null;
        var isEnded = caption.isEnded === true;
        var isTurnEnded = isEnded && caption.isTurnEnded === true;
        const out: CompactCaption = {
            turnId: turnId,
            segmentId: caption.segmentId ? String(caption.segmentId) : (lastSeg ? lastSeg.segmentId : null),
            text: text,
            isEnded: isEnded,
            isTurnEnded: isTurnEnded
        };
        if (lastSeg) {
            out.segments = clonedSegments;
            out.lastSegmentText = (typeof caption.lastSegmentText === 'string' && caption.lastSegmentText)
                ? caption.lastSegmentText
                : lastSeg.text;
        }
        return out;
    }

    function _recordCaptionSegment(turnId: string, segmentId: string, cleanText: string, pauses: CaptionPause[]) {
        if (_state.captionSegmentsTurnId !== turnId) {
            _state.captionSegmentsTurnId = turnId;
            _state.captionSegments = [];
        }
        var resolvedSegId = segmentId;
        if (!resolvedSegId) {
            var lastSeg = _state.captionSegments.length > 0
                ? _state.captionSegments[_state.captionSegments.length - 1]
                : null;
            resolvedSegId = lastSeg ? lastSeg.segmentId : 'legacy-segment-0';
        }
        for (var i = 0; i < _state.captionSegments.length; i += 1) {
            if (_state.captionSegments[i].segmentId === resolvedSegId) {
                _state.captionSegments[i] = { segmentId: resolvedSegId, text: cleanText, pauses: pauses };
                return;
            }
        }
        _state.captionSegments.push({ segmentId: resolvedSegId, text: cleanText, pauses: pauses });
    }

    function _splitCaption(text: string): CaptionPart[] {
        var said = String(text || '').replace(/\[play_music:[^\]]*(\]|$)/g, '');
        var split = window.appChatTextUtils && window.appChatTextUtils.splitCaptionParts;
        return typeof split === 'function' ? split(said) : [{ text: said }];
    }

    // 聊天条里那一行只留她说的话
    function _captionLine(parts: CaptionPart[]): { text: string; pauses: CaptionPause[] } {
        var line = window.appChatTextUtils && window.appChatTextUtils.captionLine;
        if (typeof line === 'function') return line(parts);
        return { text: parts.map(function (part) { return part.block ? '' : part.text; }).join('').replace(/\s+/g, ' ').trim(), pauses: [] };
    }

    function _writtenInChat() {
        return (window.t && window.t('chat.writtenInChat')) || '';
    }

    // 长回复说到一半换成念摘要：摘要接在前面的话后面
    function _endSpokenPrefix(spoken: string) {
        var endOpenBlock = window.appChatTextUtils && window.appChatTextUtils.endOpenBlock;
        if (typeof endOpenBlock === 'function') return endOpenBlock(spoken);
        return spoken && !/\s$/.test(spoken) ? spoken + ' ' : spoken;
    }

    // 这一段话说完了：还说不准的那一截定下来；到这儿这一轮只有代码、表格，没有一句话的，写一句「写在聊天里了」，免得空着
    function _settleCaption(ended: boolean) {
        if (!_undecidedCaption || _undecidedCaption.segmentId !== _state.captionSegmentId) return;
        emitCompactCaptionUpdate(_undecidedCaption.text, { isEnded: ended, final: true });
    }

    function emitCompactCaptionUpdate(text: string, options?: CaptionOptions) {
        var opts = options || {};
        var turnId = _state.turnId ? String(_state.turnId) : '';
        var normalizedTurnId = turnId.trim();
        if (!normalizedTurnId) return;
        if (_revokedGameCaptionTurnIds[normalizedTurnId] === true) return;
        var segmentId = _state.captionSegmentId || '';
        var parts = _splitCaption(text);
        if (opts.final === true) parts.forEach(function (part) { delete part.held; });
        var line = _captionLine(parts);
        var cleanText = line.text;
        var pauses = line.pauses;
        var hasBlock = parts.some(function (part) { return part.block && !part.held; });
        var spokeBefore = _state.captionSegmentsTurnId === turnId
            && _state.captionSegments.some(function (seg) { return seg.segmentId !== segmentId; });
        if (opts.final === true && opts.isEnded === true && !cleanText && hasBlock && !spokeBefore) {
            cleanText = _writtenInChat();
            pauses = pauses.map(function (pause) { return { at: cleanText.length, spoken: pause.spoken }; });
        }
        if (cleanText) {
            if (_unwritten.before > 0) pauses = [{ at: 0, spoken: _unwritten.before }].concat(pauses);
            _unwritten.table = -_unwritten.before;      // 记上了，再下一段不用再等
        } else {
            _unwritten.table = pauses.reduce(function (sum, pause) { return sum + pause.spoken; }, 0);
            pauses = [];
        }
        _undecidedCaption = opts.final !== true && (!cleanText || parts.some(function (part) { return part.held; }))
            ? { segmentId: segmentId, text: text }
            : null;
        // 只来了代码、表格：聊天条没有新的字，她头边还是要说一声
        if (!cleanText && !hasBlock) return;
        if (cleanText) _recordCaptionSegment(turnId, segmentId, cleanText, pauses);
        var isEnded = opts.isEnded === true;
        var isTurnEnded = isEnded && opts.isTurnEnded === true;
        var syncedToStore = !!cleanText && _syncCompactCaptionToHost({
            turnId: turnId,
            segmentId: segmentId || null,
            text: cleanText,
            pauses: pauses,
            isEnded: isEnded,
            isTurnEnded: isTurnEnded
        });
        const detail: CaptionEvent = {
            turnId: turnId,
            segmentId: segmentId,
            text: cleanText,
            pauses: pauses,
            parts: parts,
            __syncedToStore: syncedToStore
        };
        if (opts.replay === true) {
            detail.__replay = true;
            detail.isEnded = isEnded;
            detail.isTurnEnded = isTurnEnded;
        }
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
            detail: detail
        }));
    }

    // ======================== 句子分割（从 app-chat.js 复刻） ========================

    function splitIntoSentences(buffer: string) {
        const sentences: string[] = [];
        var s = normalizeAssistantText(buffer);
        var start = 0;

        function isPunctForBoundary(ch: string) {
            return ch === '\u3002' || ch === '\uFF01' || ch === '\uFF1F' || ch === '!' || ch === '?' || ch === '.' || ch === '\u2026';
        }

        function isBoundary(ch: string, next: string) {
            if (ch === '\n') return true;
            if (isPunctForBoundary(ch) && next && isPunctForBoundary(next)) return false;
            if (isPunctForBoundary(ch) && !next) return false;
            if (ch === '\u3002' || ch === '\uFF01' || ch === '\uFF1F') return true;
            if (ch === '!' || ch === '?') return true;
            if (ch === '\u2026') return true;
            if (ch === '.') {
                if (!next) return true;
                return /\s|\n|["')\]]/.test(next);
            }
            return false;
        }

        for (var i = 0; i < s.length; i++) {
            var ch = s[i];
            var next = i + 1 < s.length ? s[i + 1] : '';
            if (isBoundary(ch, next)) {
                var piece = s.slice(start, i + 1).replace(/^\s+/, '').replace(/\s+$/, '');
                if (piece) sentences.push(piece);
                start = i + 1;
            }
        }

        var rest = s.slice(start);
        return { sentences: sentences, rest: rest };
    }

    function isFullWidthJoinPunctuation(ch: string) {
        return ch === '\u3001' || ch === '\u3002' || ch === '\uFF0C' || ch === '\uFF01' ||
            ch === '\uFF1F' || ch === '\uFF1B' || ch === '\uFF1A' || ch === '\u2026' ||
            ch === '\u201D' || ch === '\u2019' || ch === ')' || ch === ']' || ch === '}' ||
            ch === '\uFF09' || ch === '\uFF3D' || ch === '\uFF5D' ||
            ch === '\u3009' || ch === '\u300B' || ch === '\u300D' || ch === '\u300F' ||
            ch === '\u3011' || ch === '\u3015' || ch === '\u3017' || ch === '\u3019' ||
            ch === '\u301B' || ch === '\u301E' || ch === '\u301F';
    }

    function getRealisticQueueItemText(item?: QueueItem) {
        if (item && typeof item === 'object') {
            return normalizeAssistantText(item.text);
        }
        return normalizeAssistantText(item);
    }

    function getRealisticQueueItemTurnId(item?: QueueItem) {
        if (item && typeof item === 'object' && item.turnId) {
            return String(item.turnId);
        }
        return getCurrentAssistantTurnId();
    }

    function createRealisticQueueItem(text: string, turnId?: string | null) {
        return {
            text: normalizeAssistantText(text),
            turnId: turnId ? String(turnId) : getCurrentAssistantTurnId()
        };
    }

    function getCommonRealisticQueueTurnId(queue: QueueItem[]) {
        var commonTurnId = '';
        for (var i = 0; i < queue.length; i++) {
            var turnId = getRealisticQueueItemTurnId(queue[i]);
            if (!turnId) return '';
            if (!commonTurnId) {
                commonTurnId = turnId;
            } else if (commonTurnId !== turnId) {
                return '';
            }
        }
        return commonTurnId;
    }

    function joinRealisticPendingPieces(pieces: QueueItem[]) {
        var joined = '';
        for (var i = 0; i < pieces.length; i++) {
            var piece = getRealisticQueueItemText(pieces[i]).replace(/^\s+/, '').replace(/\s+$/, '');
            if (!piece) continue;
            if (!joined) {
                joined = piece;
                continue;
            }
            var prev = joined.replace(/\s+$/, '');
            var prevLast = prev.charAt(prev.length - 1);
            var nextFirst = piece.replace(/^\s+/, '').charAt(0);
            var glue = (isFullWidthJoinPunctuation(prevLast) || isFullWidthJoinPunctuation(nextFirst)) ? '' : ' ';
            joined = prev + glue + piece;
        }
        return joined;
    }

    function isMiddleSplitBoundary(text: string, index: number) {
        var prev = text.charAt(index - 1);
        var next = text.charAt(index);
        return /\s/.test(prev) || /\s/.test(next) ||
            isFullWidthJoinPunctuation(prev) ||
            /[.!?;,]/.test(prev);
    }

    function splitRealisticTextNearMiddle(text: string) {
        var normalized = normalizeAssistantText(text).replace(/^\s+/, '').replace(/\s+$/, '');
        if (!normalized) return [];
        if (normalized.length < 2) return [normalized];

        var midpoint = Math.floor(normalized.length / 2);
        var splitAt = midpoint;
        for (var offset = 0; offset < normalized.length; offset++) {
            var left = midpoint - offset;
            var right = midpoint + offset;
            if (left > 0 && left < normalized.length && isMiddleSplitBoundary(normalized, left)) {
                splitAt = left;
                break;
            }
            if (right > 0 && right < normalized.length && isMiddleSplitBoundary(normalized, right)) {
                splitAt = right;
                break;
            }
        }

        var first = normalized.slice(0, splitAt).replace(/^\s+/, '').replace(/\s+$/, '');
        var second = normalized.slice(splitAt).replace(/^\s+/, '').replace(/\s+$/, '');
        if (!first || !second) return [normalized];
        return [first, second];
    }

    function rebalanceRealisticQueueIfNeeded() {
        var queue = _state.queue;
        if (!Array.isArray(queue) || queue.length <= 2) return;

        var queueTurnId = getCommonRealisticQueueTurnId(queue);
        if (!queueTurnId) return;
        var queueText = joinRealisticPendingPieces(queue);
        var splitQueue = splitRealisticTextNearMiddle(queueText);
        if (splitQueue.length > 0 && splitQueue.length <= queue.length) {
            var nextItems = splitQueue.map(function (text) {
                return createRealisticQueueItem(text, queueTurnId);
            });
            _state.queue.splice(0, _state.queue.length, ...nextItems);
        }
    }

    // ======================== 合并模式检测 ========================

    function isMergeMessagesEnabled() {
        if (typeof window.mergeMessagesEnabled !== 'undefined') return window.mergeMessagesEnabled;
        return S && S.mergeMessagesEnabled;
    }

    // ======================== 结构化文本检测（委托给共享 util） ========================

    function looksLikeStructuredRichText(text: string) {
        // 统一复用 app-chat-text-utils.js 里的唯一实现，避免与 DOM 路径分叉。
        return window.appChatTextUtils.looksLikeStructuredRichText(text);
    }

    // ======================== 音乐指令清洗（从 app-chat.js 复刻） ========================

    function findPendingMusicCommand(text: string) {
        var match = text.match(/\[[^\]]*$/);
        if (!match) return null;
        var partial = match[0].toLowerCase();
        var command = '[play_music:';
        return partial.startsWith(command) || command.startsWith(partial) ? match : null;
    }

    function cleanMusicFromChunk(rawText: string) {
        var s = normalizeAssistantText(rawText);
        if (_state.pendingMusicCommand) {
            s = _state.pendingMusicCommand + s;
            _state.pendingMusicCommand = '';
        }
        var m = findPendingMusicCommand(s);
        if (m) {
            _state.pendingMusicCommand = m[0];
            s = s.slice(0, m.index);
        }
        return s.replace(/\[play_music:[^\]]*(\]|$)/g, '');
    }

    // ======================== createAssistantBubble（覆盖） ========================

    // ---- host 未就绪时的待重发队列 ----
    // Per-source caps, not one shared 50.
    //
    // Assistant output and plugin/system posts queue here together while the
    // React host mounts. Under a single cap, evicting the oldest let a burst
    // of plugin pushes silently delete an assistant message that had been
    // waiting -- output the user would simply never see (Codex P2).
    //
    // This is the same shape, and the same answer, as the staged-image quotas
    // on the Python side: a shared budget has no correct eviction policy when
    // the entries have different owners, so each source gets its own and can
    // only ever drop its own oldest.
    var _PENDING_HOST_ASSISTANT_MAX = 50;
    var _PENDING_HOST_PLUGIN_MAX = 20;
    let _pendingHostMessages: QueuedMessage[] = [];
    const _activeSyncFlushDeliveredLists: QueuedMessage[][] = [];
    let _pendingFlushTimer: ReturnType<typeof setInterval> | null = null;

    function _isPluginPendingMessage(message: QueuedMessage) {
        return !!message && message.role === 'system';
    }

    function _queuePendingHostMessage(message: QueuedMessage) {
        var isPlugin = _isPluginPendingMessage(message);
        var cap = isPlugin ? _PENDING_HOST_PLUGIN_MAX : _PENDING_HOST_ASSISTANT_MAX;
        var sameKind = 0;
        for (var i = 0; i < _pendingHostMessages.length; i++) {
            if (_isPluginPendingMessage(_pendingHostMessages[i]) === isPlugin) {
                sameKind++;
            }
        }
        // Trim this source's OWN oldest, never the other's. Order across the
        // whole queue is preserved, so the flush still replays what survived
        // in arrival order.
        while (sameKind >= cap) {
            for (var j = 0; j < _pendingHostMessages.length; j++) {
                if (_isPluginPendingMessage(_pendingHostMessages[j]) === isPlugin) {
                    var evicted = _pendingHostMessages.splice(j, 1)[0];
                    if (evicted && typeof _restoreDroppedPendingMessageOutcomes === 'function') {
                        _restoreDroppedPendingMessageOutcomes(evicted);
                    }
                    break;
                }
            }
            sameKind--;
        }
        _pendingHostMessages.push(message);
    }

    function _tryFlushPendingHostMessages() {
        var host = getHost();
        if (_pendingHostMessages.length === 0) {
            // 队列已空，停止重试
            if (_pendingFlushTimer) { clearInterval(_pendingFlushTimer); _pendingFlushTimer = null; }
            return;
        }
        if (!host || typeof host.appendMessage !== 'function') {
            // host 尚未就绪，启动轮询重试（200ms 间隔，最多重试 50 次 ≈ 10s）
            if (!_pendingFlushTimer) {
                var _retryCount = 0;
                _pendingFlushTimer = setInterval(function () {
                    _retryCount++;
                    if (_retryCount > 50 || _pendingHostMessages.length === 0) {
                        if (_pendingFlushTimer !== null) clearInterval(_pendingFlushTimer);
                        _pendingFlushTimer = null;
                        return;
                    }
                    _tryFlushPendingHostMessages();
                }, 200);
            }
            return;
        }
        // host 就绪，按 FIFO 顺序刷入待发队列；若某条写入失败且未耗尽重试（≤3），
        // 立刻停止本批后续写入并将失败项及其后同批待发项按原序放回队首，避免同轮气泡乱序；
        // 已耗尽重试次数的失败项丢弃并继续处理后续消息。
        if (_pendingFlushTimer) { clearInterval(_pendingFlushTimer); _pendingFlushTimer = null; }
        var batch = _pendingHostMessages.splice(0);
        let remainingBatch: QueuedMessage[] = [];
        for (var i = 0; i < batch.length; i++) {
            var pendingMsg = batch[i];
            if (
                pendingMsg
                && pendingMsg.role === 'assistant'
                && pendingMsg.turnId
                && typeof _preparePendingTaskOutcomes === 'function'
            ) {
                var preparedForFlush = _preparePendingTaskOutcomes(pendingMsg);
                if (preparedForFlush) {
                    if (typeof _recordPendingMessageOutcomes === 'function') {
                        _recordPendingMessageOutcomes(pendingMsg, preparedForFlush.entries);
                    }
                    if (typeof _commitPreparedTaskOutcomes === 'function') {
                        _commitPreparedTaskOutcomes(preparedForFlush);
                    }
                }
            }
            if (appendHostMessageSafely(host, pendingMsg, 'flush_pending_host_message')) {
                if (
                    typeof _activeSyncFlushDeliveredLists !== 'undefined'
                    && _activeSyncFlushDeliveredLists.length > 0
                    && pendingMsg
                    && typeof pendingMsg === 'object'
                ) {
                    for (var dl = 0; dl < _activeSyncFlushDeliveredLists.length; dl++) {
                        _activeSyncFlushDeliveredLists[dl].push(pendingMsg);
                    }
                }
                if (pendingMsg && typeof pendingMsg === 'object') {
                    pendingMsg._nekoCommittedOutcomes = null;
                }
                if (
                    pendingMsg
                    && Array.isArray(pendingMsg._nekoDeferredMuteBubbleIds)
                    && pendingMsg._nekoDeferredMuteBubbleIds.length > 0
                    && typeof _muteBubbleIdsSpokenText === 'function'
                ) {
                    _muteBubbleIdsSpokenText(pendingMsg._nekoDeferredMuteBubbleIds);
                    pendingMsg._nekoDeferredMuteBubbleIds = null;
                }
                // Only the assistant actually speaking counts toward the
                // dialogue achievement. A plugin post queued before the host
                // mounted would otherwise unlock it here, which the direct
                // path already declines to do (Codex).
                if (pendingMsg && pendingMsg.role !== 'system') {
                    markAssistantVisibleResponseForAchievement();
                }
            } else if (pendingMsg && typeof pendingMsg === 'object') {
                var attempts = (pendingMsg._nekoFlushRetryCount || 0) + 1;
                if (attempts <= 3) {
                    try {
                        Object.defineProperty(pendingMsg, '_nekoFlushRetryCount', {
                            value: attempts,
                            writable: true,
                            configurable: true,
                            enumerable: false
                        });
                    } catch (_) {
                        pendingMsg._nekoFlushRetryCount = attempts;
                    }
                    remainingBatch = batch.slice(i);
                    break;
                }
                // 重试次数耗尽被丢弃：撤销该消息携带的 task_outcome 已提交记账并恢复待附加/暂存态，
                // 避免后续重发或新气泡被永久拦截。
                if (typeof _restoreDroppedPendingMessageOutcomes === 'function') {
                    _restoreDroppedPendingMessageOutcomes(pendingMsg);
                }
            }
        }
        if (remainingBatch.length > 0) {
            var newlyQueued = _pendingHostMessages.splice(0);
            for (var r = 0; r < remainingBatch.length; r++) {
                _queuePendingHostMessage(remainingBatch[r]);
            }
            for (var n = 0; n < newlyQueued.length; n++) {
                _queuePendingHostMessage(newlyQueued[n]);
            }
            if (!_pendingFlushTimer && typeof setInterval === 'function') {
                var _failedRetryTicks = 0;
                _pendingFlushTimer = setInterval(function () {
                    _failedRetryTicks++;
                    if (_failedRetryTicks > 3 || _pendingHostMessages.length === 0) {
                        if (_pendingFlushTimer !== null) clearInterval(_pendingFlushTimer);
                        _pendingFlushTimer = null;
                        return;
                    }
                    _tryFlushPendingHostMessages();
                }, 250);
            }
        }
    }

    // 供 response_discarded 等外部逻辑按 msgId 清理待发队列
    function _clearPendingHostMessagesByIds(idsToRemove: string[]) {
        if (!idsToRemove || idsToRemove.length === 0 || _pendingHostMessages.length === 0) return;
        const idSet: Record<string, boolean> = {};
        for (var i = 0; i < idsToRemove.length; i++) { idSet[idsToRemove[i]] = true; }
        _pendingHostMessages = _pendingHostMessages.filter(function (m) {
            return !(m && m.id && idSet[m.id]);
        });
    }

    // 队列里的消息还没进 host，host.updateMessage 够不到它们。turn end 会在
    // host 挂载前就到（结构化 passthrough 的 blocks 一次性写完，后端紧接着
    // 发 turn end），此时若不就地改写，flush 出来的就是一个永远转圈的气泡。
    function _patchPendingHostMessage(messageId: string, patch: Partial<ChatMessage>) {
        if (!messageId || _pendingHostMessages.length === 0) return false;
        for (var i = 0; i < _pendingHostMessages.length; i++) {
            var pending = _pendingHostMessages[i];
            if (!pending || pending.id !== messageId) continue;
            Object.assign(pending, patch);
            return true;
        }
        return false;
    }

    function _resetReactChatSwitchState() {
        // app-character.js calls this BEFORE socket teardown; stash pre-switch
        // turn identity + display/spoken/caption state so ONLY an exact failed-switch
        // rollback restores turnId & compact captions without reviving cancelled queue work.
        var priorSnapshot = _state.turnId ? captureSwitchSnapshot() : null;
        pipelineReset('character-switch');
        _suspendedSwitchSnapshot = priorSnapshot;
    }

    function pipelineReset(reason?: string) {
        var resolvedReason = reason ? String(reason) : 'manual';
        _suspendedSwitchSnapshot = null;
        _state.version += 1;
        _state.resetEpoch += 1;
        _state.turnVersionFresh = false;
        _state.syncFlushTokens = [];
        _state.queue = [];
        _state.processingOwner = null;
        _state.isProcessingQueue = false;
        _state.buffer = '';
        _state.fullText = '';
        _state.endSealed = false;
        _state.activeBubble = null;
        _state.turnBubbles = [];
        _state.turnAttachments = [];
        _state.pendingMusicCommand = '';
        _state.isStructured = false;
        _state.structuredStreaming = false;
        _state.spokenText = '';
        _state.spokenSplit = false;
        _state.turnId = null;
        _state.lastBubbleTime = 0;
        _state.spokenAwaitingBubble = false;
        _state.captionSegmentTurnId = '';
        _state.captionSegmentSeq = 0;
        _state.captionSegmentId = '';
        _state.captionSegmentsTurnId = '';
        _state.captionSegments = [];
        _state.requestId = null;

        if (resolvedReason === 'character-switch' || resolvedReason === 'session-reset') {
            if (window.NekoPluginViews) window.NekoPluginViews.clear();
            _pendingHostMessages = [];
            if (_pendingFlushTimer) {
                clearInterval(_pendingFlushTimer);
                _pendingFlushTimer = null;
            }
            _clearTaskOutcomeQueues();
            _syncCompactCaptionToHost(null);
        }

        _cancelDrainWaiters();
        if (window.nekoReplyTail) window.nekoReplyTail.changed();
        _notifySubscribers({
            type: 'reset',
            reason: resolvedReason,
            version: _state.version
        });
    }

    function markAssistantVisibleResponseForAchievement() {
        if (window.appChat && typeof window.appChat.markAssistantVisibleResponse === 'function') {
            window.appChat.markAssistantVisibleResponse();
            return;
        }
        markAssistantVisibleResponse();
    }

    function appendHostMessageSafely(host: MaybeHost, message: ChatMessage | null, context: string) {
        if (!message || !host || typeof host.appendMessage !== 'function') return false;
        try {
            host.appendMessage(message);
            return true;
        } catch (error) {
            console.warn('[ChatAdapter] host.appendMessage failed', context || '', error);
            return false;
        }
    }

    function createAssistantBubble(sentence: string, options?: BubbleOptions) {
        options = options || {};
        var host = getHost();
        var cleanSentence = (sentence || '').replace(/\[play_music:[^\]]*(\]|$)/g, '');
        var explicitTurnId = options.turnId ? String(options.turnId) : '';
        if (!explicitTurnId && !options.suppressTurnStart && typeof window.ensureAssistantTurnStarted === 'function') {
            window.ensureAssistantTurnStarted('create_assistant_bubble');
        }
        var msgId = nextReactMessageId('assistant');
        var timeStr = getCurrentTimeString();
        var bubbleStatus = (options && options.status)
            ? options.status
            : (_state.endSealed ? 'sent' : 'streaming');
        var previousTurnId = _state.turnId;
        var msg = null;
        if (explicitTurnId) {
            _state.turnId = explicitTurnId;
        }
        try {
            msg = buildMessage(msgId, 'assistant', getCurrentAssistantName(), timeStr, cleanSentence, bubbleStatus);
        } finally {
            if (explicitTurnId) {
                _state.turnId = previousTurnId || null;
            }
        }
        var preparedPendingOutcomes = null;
        if (msg) {
            _applySpokenStreamTextToMessageObject(msg);
        }

        var appendedToHost = false;
        var queuedToPending = false;
        if (msg && host && typeof host.appendMessage === 'function') {
            // host 就绪，先重放待发队列再准备待附加结果卡：若前序失败气泡 A 在本次刷新中被丢弃并恢复了
            // 结果卡 D，紧随其后的同轮气泡 B 可立即接收 D；若队列仍有积压则顺排其后并延迟静音同段旧气泡
            _bindPowerDetailBridgeToHost(host);
            _tryFlushPendingHostMessages();
            preparedPendingOutcomes = _preparePendingTaskOutcomes(msg);
            if (_pendingHostMessages.length > 0) {
                _attachDeferredMuteBubbleIds(msg, msgId);
                _recordPendingMessageOutcomes(msg, preparedPendingOutcomes && preparedPendingOutcomes.entries);
                _queuePendingHostMessage(msg);
                _commitPreparedTaskOutcomes(preparedPendingOutcomes);
                queuedToPending = true;
            } else {
                appendedToHost = appendHostMessageSafely(host, msg, 'create_assistant_bubble');
                if (appendedToHost) {
                    _commitPreparedTaskOutcomes(preparedPendingOutcomes);
                    _muteEarlierSegmentBubblesSpokenText(msgId);
                }
            }
        } else if (msg) {
            // host 尚未初始化，放入待重发队列而非静默丢弃；延迟到刷入宿主成功后再静音同段旧气泡
            console.warn('[ChatAdapter] host not ready, queuing message', msgId);
            preparedPendingOutcomes = _preparePendingTaskOutcomes(msg);
            _attachDeferredMuteBubbleIds(msg, msgId);
            _recordPendingMessageOutcomes(msg, preparedPendingOutcomes && preparedPendingOutcomes.entries);
            _queuePendingHostMessage(msg);
            _commitPreparedTaskOutcomes(preparedPendingOutcomes);
            queuedToPending = true;
        }

        var ref = createVirtualBubbleRef(msgId);
        ref.textContent = '[' + timeStr + '] \u{1F380} ' + cleanSentence;
        ref._stableTime = timeStr;
        ref._deliveryOutcome = !msg
            ? 'skipped'
            : (appendedToHost ? 'appended' : (queuedToPending ? 'queued' : 'failed'));
        ref._pendingHostMessageRef = queuedToPending ? msg : null;

        _state.spokenAwaitingBubble = false;
        _state.turnVersionFresh = false;
        _state.activeBubble = ref;
        if (!Array.isArray(_state.turnBubbles)) _state.turnBubbles = [];
        _state.turnBubbles.push(ref);

        if (appendedToHost) {
            markAssistantVisibleResponseForAchievement();
        }

        _notifySubscribers({ type: 'bubble-created', messageId: msgId, turnId: explicitTurnId || _state.turnId });

        return ref;
    }

    // ======================== processRealisticQueue（覆盖） ========================

    function createRealisticQueueOwnerToken() {
        return 'realistic-queue-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    }

    async function processRealisticQueue(queueVersion?: number) {
        queueVersion = queueVersion || (_state.version || 0);
        if (_state.processingOwner) return;
        var processingOwner = createRealisticQueueOwnerToken();
        _state.processingOwner = processingOwner;
        _state.isProcessingQueue = true;
        _notifySubscribers({ type: 'queue-start', version: queueVersion });

        try {
            while (_state.queue && _state.queue.length > 0) {
                if (_state.processingOwner !== processingOwner) {
                    break;
                }
                // 版本变更说明新一轮已开始（isNewMessage），旧队列
                // 已由 _flushPendingRealisticQueue 同步渲染完毕，此处
                // 仅需退出，不再处理任何剩余项。
                if ((_state.version || 0) !== queueVersion) {
                    console.warn('[RealisticQueue] version mismatch (got %d, current %d), exiting loop',
                        queueVersion, _state.version || 0);
                    break;
                }

                var now = Date.now();
                var timeSinceLastBubble = now - (_state.lastBubbleTime || 0);
                if (_state.lastBubbleTime > 0 && timeSinceLastBubble < 2000) {
                    await new Promise(function (resolve) { setTimeout(resolve, 2000 - timeSinceLastBubble); });
                }

                if ((_state.version || 0) !== queueVersion) {
                    console.warn('[RealisticQueue] version changed during sleep (got %d, current %d), exiting',
                        queueVersion, _state.version || 0);
                    break;
                }
                if (_state.processingOwner !== processingOwner) {
                    break;
                }

                var item = _state.queue.shift();
                var itemText = getRealisticQueueItemText(item);
                if (itemText && (_state.version || 0) === queueVersion) {
                    createAssistantBubble(itemText, {
                        turnId: getRealisticQueueItemTurnId(item),
                        status: _state.endSealed ? 'sent' : 'streaming'
                    });
                    if ((_state.version || 0) === queueVersion && _state.processingOwner === processingOwner) {
                        _state.lastBubbleTime = Date.now();
                    }
                }
            }
        } finally {
            if (_state.processingOwner === processingOwner) {
                _state.processingOwner = null;
                if (_state.isProcessingQueue) {
                    _state.isProcessingQueue = false;
                    if (_state.queue && _state.queue.length > 0) {
                        processRealisticQueue(_state.version || 0);
                    } else if (_isQueueDrained()) {
                        _maybeResolveDrainedWaiters();
                        window.dispatchEvent(new Event('neko-realistic-queue-idle'));
                        _notifySubscribers({ type: 'queue-idle', version: _state.version });
                    }
                }
            }
            if (window.nekoReplyTail) window.nekoReplyTail.changed();
        }
    }

    // ======================== renderStructuredAssistantMessage（React 版） ========================

    function renderStructuredAssistantMessage(fullText: string) {
        const host = getHost();
        if (!host) return 'failed';

        var cleanFullText = normalizeAssistantText(fullText).replace(/\[play_music:[^\]]*(\]|$)/g, '').trim();
        if (!cleanFullText) return 'failed';

        var existingBubbles = Array.isArray(_state.turnBubbles)
            ? _state.turnBubbles.slice()
            : [];
        var canUpgradeExisting = existingBubbles.length > 0 && Boolean(_state.activeBubble);

        // 先收集待折叠旧气泡上的全部 task_outcome，但不提前删气泡或改窗口状态；
        // 仅在宿主写入（新建或更新）成功后才提交待附加项并移除旧气泡，避免失败丢卡。
        var bubblesToRemove = canUpgradeExisting
            ? (existingBubbles.length > 1 ? existingBubbles.slice(0, -1) : [])
            : existingBubbles;
        var survivingBubble = canUpgradeExisting ? existingBubbles[existingBubbles.length - 1] : null;
        const oldIds: string[] = [];
        for (var oi = 0; oi < bubblesToRemove.length; oi++) {
            var ob = bubblesToRemove[oi];
            if (ob && ob.dataset && ob.dataset.reactChatMessageId) {
                oldIds.push(ob.dataset.reactChatMessageId);
            }
        }
        var collapsedOutcomeBlocks = _collectTaskOutcomeBlocksFromMessageIds(oldIds);

        function removeCollapsedBubbles() {
            if (!host || typeof host.removeMessage !== 'function') return;
            for (var bi = 0; bi < bubblesToRemove.length; bi++) {
                var oldBubble = bubblesToRemove[bi];
                if (oldBubble && oldBubble.dataset && oldBubble.dataset.reactChatMessageId) {
                    host.removeMessage(oldBubble.dataset.reactChatMessageId);
                }
            }
        }

        // 无现有气泡 → 创建新的
        if (!canUpgradeExisting) {
            var msgId = nextReactMessageId('assistant');
            var timeStr = getCurrentTimeString();
            var msg = buildMessage(msgId, 'assistant', getCurrentAssistantName(), timeStr, cleanFullText, 'streaming');
            var preparedStructuredNew = null;
            if (msg) {
                if (collapsedOutcomeBlocks.length > 0) {
                    var collapsedMerged = _prepareMergedTaskOutcomeBlocks(null, msg.turnId, msg.blocks, collapsedOutcomeBlocks);
                    msg.blocks = collapsedMerged.blocks;
                    preparedStructuredNew = collapsedMerged.prepared;
                } else {
                    preparedStructuredNew = _preparePendingTaskOutcomes(msg);
                }
                _applySpokenStreamTextToMessageObject(msg);
            }
            var appendedToHost = appendHostMessageSafely(host, msg, 'render_structured_assistant_message');
            if (!appendedToHost) return 'failed';
            _commitPreparedTaskOutcomes(preparedStructuredNew);
            removeCollapsedBubbles();

            var ref = createVirtualBubbleRef(msgId);
            ref._stableTime = timeStr;
            _state.spokenAwaitingBubble = false;
            _state.activeBubble = ref;
            _state.turnBubbles = [ref];
            markAssistantVisibleResponseForAchievement();
            return 'created';
        }

        // 升级现有气泡（若 activeBubble 指向待折叠旧气泡则对齐到保留气泡）
        if (!_state.activeBubble) return 'failed';
        var existing = (bubblesToRemove.indexOf(_state.activeBubble) !== -1 && survivingBubble)
            ? survivingBubble
            : _state.activeBubble;
        var msgIdExisting = existing.dataset.reactChatMessageId;
        var stableTime = existing._stableTime || getCurrentTimeString();
        var updatedMsg = buildMessage(msgIdExisting, 'assistant', getCurrentAssistantName(), stableTime, cleanFullText, 'streaming');
        if (updatedMsg) {
            var mergedStructured = _prepareMergedTaskOutcomeBlocks(msgIdExisting, updatedMsg.turnId, updatedMsg.blocks, collapsedOutcomeBlocks);
            const updatePatch: Partial<ChatMessage> = {
                author: updatedMsg.author,
                time: updatedMsg.time,
                avatarUrl: updatedMsg.avatarUrl,
                blocks: mergedStructured.blocks,
                status: 'streaming'
            };
            _applySpokenStreamTextToMessageObject(updatePatch);
            if (_updateHostMessageSafely(host, msgIdExisting, updatePatch, { streamText: true, pendingMusicCommand: _state.pendingMusicCommand })) {
                _commitPreparedTaskOutcomes(mergedStructured.prepared);
                removeCollapsedBubbles();
                _state.turnBubbles = [existing];
                _state.activeBubble = existing;
                return 'updated';
            }
        }
        return 'failed';
    }

    // ======================== _flushPendingRealisticQueue（新增辅助函数） ========================
    // 同步渲染 realistic 队列中所有待处理句子，并使正在运行的
    // async processRealisticQueue 循环失效。
    // 用于 isNewMessage 开始新一轮或模式切换时，确保旧轮句子不被丢弃。
    function _countVisibleTurnBubbles() {
        var list = Array.isArray(_state.turnBubbles) ? _state.turnBubbles : [];
        var count = 0;
        for (var i = 0; i < list.length; i++) {
            var item = list[i];
            if (item && item._deliveryOutcome !== 'failed' && item._deliveryOutcome !== 'skipped') {
                count += 1;
            }
        }
        return count;
    }

    function _flushPendingRealisticQueue(options?: { suppressTurnStart?: boolean }) {
        var suppressTurnStart = Boolean(options && options.suppressTurnStart);
        var flushResetEpoch = _state.resetEpoch || 0;
        var hadActiveAsyncWorker = Boolean(_state.isProcessingQueue || _state.processingOwner);
        // 无论队列是否为空，都要先释放处理锁，避免 stale owner 阻塞下一轮。
        _state.isProcessingQueue = false;
        _state.processingOwner = null;
        var queue = _state.queue;
        if (!Array.isArray(queue) || queue.length === 0) {
            if (_isQueueDrained()) {
                _maybeResolveDrainedWaiters();
                if (hadActiveAsyncWorker) {
                    window.dispatchEvent(new Event('neko-realistic-queue-idle'));
                }
            }
            if ((_state.resetEpoch || 0) !== flushResetEpoch) {
                return { completed: false, invalidated: true, allRetained: true };
            }
            return { completed: true, invalidated: false, allRetained: true };
        }
        var items = queue.slice();
        _state.queue = [];
        var flushToken = { id: ++_syncFlushSeq };
        if (!Array.isArray(_state.syncFlushTokens)) _state.syncFlushTokens = [];
        _state.syncFlushTokens.push(flushToken);
        var allRetained = true;
        const queuedBatchMessages: QueuedMessage[] = [];
        const deliveredBatchMessages: QueuedMessage[] = [];
        _activeSyncFlushDeliveredLists.push(deliveredBatchMessages);
        try {
            try {
                // 同步创建所有待排队的 bubble；每条提交前复查 resetEpoch，仅在真正抢占
                //（reset / beginTurn / 新段切换）时中止批次，同时 finally 无条件释放本层 token。
                for (var i = 0; i < items.length; i++) {
                    if ((_state.resetEpoch || 0) !== flushResetEpoch) {
                        return { completed: false, invalidated: true, allRetained: allRetained };
                    }
                    try {
                        var flushedRef = createAssistantBubble(getRealisticQueueItemText(items[i]), {
                            turnId: getRealisticQueueItemTurnId(items[i]),
                            status: _state.endSealed ? 'sent' : 'streaming',
                            suppressTurnStart: suppressTurnStart
                        });
                        if (!flushedRef || flushedRef._deliveryOutcome === 'failed') {
                            allRetained = false;
                        } else if (flushedRef._deliveryOutcome === 'queued' && flushedRef._pendingHostMessageRef) {
                            queuedBatchMessages.push(flushedRef._pendingHostMessageRef);
                        }
                    } catch (_) {
                        allRetained = false;
                    }
                }
                if ((_state.resetEpoch || 0) !== flushResetEpoch) {
                    return { completed: false, invalidated: true, allRetained: allRetained };
                }
            } finally {
                if (Array.isArray(_state.syncFlushTokens)) {
                    var tokenIdx = _state.syncFlushTokens.indexOf(flushToken);
                    if (tokenIdx >= 0) {
                        _state.syncFlushTokens.splice(tokenIdx, 1);
                    }
                }
            }
            if (_isQueueDrained()) {
                _maybeResolveDrainedWaiters();
                window.dispatchEvent(new Event('neko-realistic-queue-idle'));
            }
            if (window.nekoReplyTail) window.nekoReplyTail.changed();
            if ((_state.resetEpoch || 0) !== flushResetEpoch) {
                return { completed: false, invalidated: true, allRetained: allRetained };
            }
            if (allRetained && queuedBatchMessages.length > 0) {
                var pendingSet = typeof Set === 'function' ? new Set(_pendingHostMessages) : null;
                var deliveredSet = typeof Set === 'function' ? new Set(deliveredBatchMessages) : null;
                for (var qi = 0; qi < queuedBatchMessages.length; qi++) {
                    var queuedMsg = queuedBatchMessages[qi];
                    var stillPending = pendingSet
                        ? pendingSet.has(queuedMsg)
                        : _pendingHostMessages.indexOf(queuedMsg) !== -1;
                    var deliveredToHost = deliveredSet
                        ? deliveredSet.has(queuedMsg)
                        : deliveredBatchMessages.indexOf(queuedMsg) !== -1;
                    if (!stillPending && !deliveredToHost) {
                        allRetained = false;
                        break;
                    }
                }
            }
            return { completed: true, invalidated: false, allRetained: allRetained };
        } finally {
            var dlIdx = _activeSyncFlushDeliveredLists.indexOf(deliveredBatchMessages);
            if (dlIdx >= 0) {
                _activeSyncFlushDeliveredLists.splice(dlIdx, 1);
            }
        }
    }

    // ======================== appendMessage（覆盖核心） ========================

    function appendMessage(text: string, sender: string, isNewMessage?: boolean, options?: AppendOptions) {
        if (typeof isNewMessage === 'undefined') isNewMessage = true;
        options = options || {};
        if (options.expectedVersion !== undefined && options.expectedVersion !== _state.version) {
            return false;
        }
        var structuredResponseBlocks = structuredBlocksFrom(options.blocks);
        var uiEnabled = options.ui_enabled !== undefined ? options.ui_enabled : options.uiEnabled;
        var ttsEnabled = options.tts_enabled !== undefined ? options.tts_enabled : options.ttsEnabled;
        var ttsCutover = options.tts_cutover !== undefined ? options.tts_cutover : options.ttsCutover;
        var optionTurnId = options.turn_id !== undefined ? options.turn_id : options.turnId;
        var optionDeliveryIds = Array.isArray(options.delivery_ids)
            ? options.delivery_ids
            : (Array.isArray(options.deliveryIds) ? options.deliveryIds : null);

        var host = getHost();
        if (host) _bindPowerDetailBridgeToHost(host);
        let resolvedTurnId = '';
        let startNewSegment = false;
        let streamingText = '';
        let cleanText = '';
        var visibleBubblesBefore = _countVisibleTurnBubbles();
        var createdVisibleBubble = false;

        // 维护"本段 AI 回复"的完整文本（emotion analysis / subtitle 需要）
        if (sender === 'assistant') {
            resolvedTurnId = optionTurnId ? String(optionTurnId).trim() : getCurrentAssistantTurnId();

            // 超长回复切换至小模型摘要后的纯口播片（ui_enabled === false && tts_enabled === true）：
            // 只累积到 spokenStreamText 并推进字幕/胶囊口播流，绝不重复拼入主气泡正文。
            if (uiEnabled === false && ttsEnabled === true) {
                var startNewSpokenSegment = isNewMessage || _state.endSealed;
                var reuseFreshSpokenTurnVersion = _state.turnVersionFresh === true
                    && isNewMessage
                    && !_state.endSealed
                    && (!_state.queue || _state.queue.length === 0);
                _state.turnVersionFresh = false;
                if (startNewSpokenSegment) {
                    _suspendedSwitchSnapshot = null;
                    if (!reuseFreshSpokenTurnVersion) {
                        var spokenFlushRes = _flushPendingRealisticQueue();
                        if (spokenFlushRes.invalidated) {
                            return false;
                        }
                        _state.version = (_state.version || 0) + 1;
                        _state.resetEpoch += 1;
                        _state.syncFlushTokens = [];
                        _cancelDrainWaiters(function (w) { return w.version !== _state.version; });
                    }
                    _state.fullText = '';
                    _state.spokenText = '';
                    _state.pendingMusicCommand = '';
                    _state.structuredStreaming = false;
                    _state.isStructured = false;
                    _state.endSealed = false;
                    _state.spokenAwaitingBubble = true;
                    _state.turnBubbles = [];
                    _state.turnAttachments = [];
                    _state.activeBubble = null;
                    if (!reuseFreshSpokenTurnVersion) {
                        beginCompactCaptionSegment();
                        if (typeof window.beginSubtitleTurn === 'function') {
                            window.beginSubtitleTurn();
                        }
                    }
                }
                resolvedTurnId = optionTurnId ? String(optionTurnId).trim() : getCurrentAssistantTurnId();
                if (optionDeliveryIds && optionDeliveryIds.length > 0 && resolvedTurnId) {
                    _queueStagedDeliveriesForTurn(optionDeliveryIds, resolvedTurnId);
                }
                _state.spokenSplit = true;
                var prevSpoken = typeof _state.spokenText === 'string' ? _state.spokenText : '';
                if (ttsCutover === true) prevSpoken = _endSpokenPrefix(prevSpoken);
                _state.spokenText = prevSpoken + normalizeAssistantText(text);
                var spokenClean = _state.spokenText.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim();
                if (spokenClean) {
                    _state.isStructured = false;
                    if (typeof window.updateSubtitleStreamingText === 'function') {
                        window.updateSubtitleStreamingText(spokenClean);
                    }
                    emitCompactCaptionUpdate(spokenClean);
                    _syncSpokenStreamTextToActiveBubble(spokenClean, resolvedTurnId);
                }
                _notifySubscribers({ type: 'spoken-chunk', turnId: resolvedTurnId || _state.turnId });
                if (typeof options._onSpokenApplied === 'function') {
                    options._onSpokenApplied();
                }
                return false;
            }
            if (uiEnabled === false) {
                if (optionDeliveryIds && optionDeliveryIds.length > 0 && resolvedTurnId) {
                    _queueStagedDeliveriesForTurn(optionDeliveryIds, resolvedTurnId);
                }
                return false;
            }

            // ── Segment boundary detection ──────────────────────────────────
            // 一个 dialog turn 内可能出现多段独立的 AI 回复，每段都是一个
            // 完整的 utterance（独立音频、独立 turn_end、独立 emotion）：
            //
            //   Path A (multi-response-item)：realtime LLM 同一对话轮里连发
            //     N 次 response.created，服务端 omni_realtime_client 每次都
            //     把 _is_first_text_chunk 复位为 True，所以 seg2 首 chunk
            //     也以 isNewMessage=true 抵达。turn_end_1 一定在 seg2 chunks
            //     之前发出（handle_response_complete 同步 await）。
            //
            //   Path B (late continuation)：Gemini Live 在 response.done 之后
            //     的 _ai_recent_activity_window 内还能来 chunk（典型 case：
            //     tool 调用前后两段台词）。服务端不重置 _is_first_text_chunk，
            //     前端拿到的是 isNewMessage=false。但 turn_end 已经发过且
            //     adapter 已把上一段气泡置 'sent' —— React StreamingText
            //     会在 status sent→streaming 切换时 re-mount + settledLen
            //     复位，导致 seg2 文字视觉上闪没。
            //
            // turn_end handler (app-websocket.js) 在两条路径之间都设
            // window._assistantTurnEndSealed = true。本段第一个 chunk 看到
            // sealed && !isNewMessage 即为 Path B 的虚拟"段起点"，与
            // Path A 的 isNewMessage=true 统一走同一套 per-segment reset。
            startNewSegment = isNewMessage || !!_state.endSealed;
            var reuseFreshTurnVersion = _state.turnVersionFresh === true
                && isNewMessage
                && !_state.endSealed
                && (!_state.queue || _state.queue.length === 0);
            _state.turnVersionFresh = false;
            if (startNewSegment) {
                _suspendedSwitchSnapshot = null;
                // 同步渲染旧队列中所有待处理句子，防止 processRealisticQueue
                // 的 async 循环因 version 变更而静默丢弃队列中剩余的句子。
                if (!reuseFreshTurnVersion) {
                    var textFlushRes = _flushPendingRealisticQueue();
                    if (textFlushRes.invalidated) {
                        return false;
                    }
                    _state.version = (_state.version || 0) + 1;
                    _state.resetEpoch += 1;
                    _state.syncFlushTokens = [];
                    _cancelDrainWaiters(function (w) { return w.version !== _state.version; });
                }
                _state.fullText = '';
                _state.spokenText = '';
                _state.spokenSplit = false;
                _state.spokenAwaitingBubble = false;
                _state.pendingMusicCommand = '';
                _state.structuredStreaming = false;
                _state.isStructured = false;
                _state.endSealed = false;
                if (!reuseFreshTurnVersion) {
                    beginCompactCaptionSegment();
                }
                // Per-segment scoping for cleanup. response_discarded /
                // user-activity-cancel 都只针对当前 in-flight response item，
                // 不应跨段抹掉已经完成的上一段气泡 —— per-segment 才对。
                // activeBubble 也显式置 null，防止
                // renderStructuredAssistantMessage 把上一段气泡误当成"当前段
                // 已建气泡"走 collapse + upgrade 把它覆盖掉。
                _state.turnBubbles = [];
                _state.turnAttachments = [];
                _state.activeBubble = null;
                visibleBubblesBefore = 0;
                // 字幕闸门 reset：上一段 turn_end 触发的 translateAndShowSubtitle
                // 会把 isCurrentTurnFinalized 置 true；不重置就会把本段首个
                // chunk 的 updateSubtitleStreamingText 静默丢弃。
                if (!reuseFreshTurnVersion && typeof window.beginSubtitleTurn === 'function') {
                    window.beginSubtitleTurn();
                }
            }
            resolvedTurnId = optionTurnId ? String(optionTurnId).trim() : getCurrentAssistantTurnId();
            if (optionDeliveryIds && optionDeliveryIds.length > 0 && resolvedTurnId) {
                _queueStagedDeliveriesForTurn(optionDeliveryIds, resolvedTurnId);
            }
            var prevFull = typeof _state.fullText === 'string' ? _state.fullText : '';
            _state.fullText = prevFull + normalizeAssistantText(text);

            // 常驻字幕流式写入（adapter 是生产常驻路径；PR #777 漏了这段，导致 React
            // 聊天窗口下字幕只能等 turn_end 才首次出现，视觉上像"一口气显示"）。
            // 结构化命中时改走 [markdown] 占位，turn_end 跳过翻译。
            // 若 tts_enabled === false（超长回复切点后的纯界面正文），只入主气泡，
            // 不进入字幕与胶囊口播流。
            streamingText = _state.fullText.replace(/\[play_music:[^\]]*(\]|$)/g, '');
            if (ttsEnabled === false) {
                _state.spokenSplit = true;
            } else {
                var prevSpokenNormal = typeof _state.spokenText === 'string' ? _state.spokenText : '';
                _state.spokenText = prevSpokenNormal + normalizeAssistantText(text);
                var spokenStreamingText = _state.spokenSplit
                    ? _state.spokenText.replace(/\[play_music:[^\]]*(\]|$)/g, '')
                    : streamingText;
                if (!_state.isStructured && looksLikeStructuredRichText(spokenStreamingText)) {
                    _state.isStructured = true;
                }
                if (_state.isStructured) {
                    if (typeof window.markSubtitleStructured === 'function') {
                        window.markSubtitleStructured();
                    }
                } else if (typeof window.updateSubtitleStreamingText === 'function') {
                    window.updateSubtitleStreamingText(spokenStreamingText);
                }
                emitCompactCaptionUpdate(spokenStreamingText);
            }
        }

        // Reached only by a gemini_response frame carrying `blocks`, which
        // today is emitted solely by LLMSessionManager.passthrough_to_chat_bubble
        // — a helper with no production caller (see main_logic/core/turn.py).
        // Plugin chat pushes render through chat_blocks / appendReactChatBlocks
        // as system messages instead, so this branch is test-only for now.
        // It still participates in the normal assistant turn lifecycle, and the
        // React host receives the already-structured blocks directly instead
        // of forcing them through the text sentence/markdown pipeline.
        if (sender === 'assistant' && structuredResponseBlocks.length > 0) {
            var structuredMessageId = nextReactMessageId('assistant');
            var structuredAuthor = getCurrentAssistantName();
            const structuredMessage: QueuedMessage = {
                id: structuredMessageId,
                role: 'assistant',
                author: structuredAuthor,
                time: getCurrentTimeString(),
                createdAt: Date.now(),
                turnId: _state.turnId
                    ? String(_state.turnId)
                    : undefined,
                avatarLabel: structuredAuthor
                    ? String(structuredAuthor).trim().slice(0, 1).toUpperCase()
                    : undefined,
                avatarUrl: getAssistantAvatarUrl() || undefined,
                blocks: structuredResponseBlocks,
                status: 'streaming'
            };
            _applySpokenStreamTextToMessageObject(structuredMessage);
            var preparedPassthrough = null;
            if (host && typeof host.appendMessage === 'function') {
                _tryFlushPendingHostMessages();
                preparedPassthrough = _preparePendingTaskOutcomes(structuredMessage);
                if (!appendHostMessageSafely(host, structuredMessage, 'structured_passthrough')) {
                    return false;
                }
                _commitPreparedTaskOutcomes(preparedPassthrough);
                markAssistantVisibleResponseForAchievement();
            } else {
                console.warn('[ChatAdapter] host not ready, queuing structured passthrough', structuredMessageId);
                preparedPassthrough = _preparePendingTaskOutcomes(structuredMessage);
                _recordPendingMessageOutcomes(structuredMessage, preparedPassthrough && preparedPassthrough.entries);
                _queuePendingHostMessage(structuredMessage);
                _commitPreparedTaskOutcomes(preparedPassthrough);
                _tryFlushPendingHostMessages();
            }
            var structuredRef = createVirtualBubbleRef(structuredMessageId);
            _state.activeBubble = structuredRef;
            if (!Array.isArray(_state.turnBubbles)) _state.turnBubbles = [];
            _state.turnBubbles.push(structuredRef);
            _notifySubscribers({ type: 'chunk', sender: sender, isNewMessage: !!isNewMessage, createdVisibleBubble: true });
            return true;
        }

        if (sender === 'assistant') {
            cleanText = cleanMusicFromChunk(text);
            if (!options.skipMutedLipSync) {
                window.appMutedLipSync?.appendText(cleanText, resolvedTurnId, startNewSegment);
            }
        }

        // ---------- assistant + realistic 模式 ----------
        if (sender === 'assistant' && !isMergeMessagesEnabled()) {
            if (startNewSegment) {
                _state.buffer = '';
                _state.queue = [];
                _state.lastBubbleTime = 0;
            }

            var prev = typeof _state.buffer === 'string' ? _state.buffer : '';
            var combined = prev + cleanText;
            combined = combined.replace(/\[play_music:[^\]]*(\]|$)/g, '');

            // structured text detection
            if (looksLikeStructuredRichText(streamingText) || looksLikeStructuredRichText(combined)) {
                var hadActiveRealisticQueue = _state.isProcessingQueue || (_state.queue && _state.queue.length > 0);
                _state.structuredStreaming = true;
                _state.buffer = combined;
                _state.queue = [];
                _state.isProcessingQueue = false;
                _state.processingOwner = null;
                var structuredRenderResult = renderStructuredAssistantMessage(streamingText || combined);
                _maybeResolveDrainedWaiters();
                if (hadActiveRealisticQueue && _isQueueDrained()) {
                    window.dispatchEvent(new Event('neko-realistic-queue-idle'));
                    if (window.nekoReplyTail) window.nekoReplyTail.changed();
                }
                createdVisibleBubble = structuredRenderResult === 'created';
                _notifySubscribers({ type: 'chunk', sender: sender, isNewMessage: !!isNewMessage, structured: true, createdVisibleBubble: createdVisibleBubble });
                return createdVisibleBubble;
            }

            var splitResult = splitIntoSentences(combined);
            _state.buffer = splitResult.rest;

            if (splitResult.sentences.length > 0) {
                if (!Array.isArray(_state.queue)) _state.queue = [];
                var queueTurnId = getCurrentAssistantTurnId();
                _state.queue.push.apply(_state.queue, splitResult.sentences.map(function (sentence) {
                    return createRealisticQueueItem(sentence, queueTurnId);
                }));
                rebalanceRealisticQueueIfNeeded();
                processRealisticQueue(_state.version || 0);
                createdVisibleBubble = _countVisibleTurnBubbles() > visibleBubblesBefore;
            }

        // ---------- assistant + merge 模式 + 新段（含 isNewMessage 与 post-seal） ----------
        } else if (sender === 'assistant' && isMergeMessagesEnabled() && startNewSegment) {
            _state.buffer = '';
            _state.queue = [];
            _state.lastBubbleTime = 0;

            if (cleanText.trim() && host) {
                var msgId = nextReactMessageId('assistant');
                var timeStr = getCurrentTimeString();
                var msg = buildMessage(msgId, 'assistant', getCurrentAssistantName(), timeStr, cleanText, 'streaming');
                var preparedMergeNew = null;
                if (msg) {
                    _applySpokenStreamTextToMessageObject(msg);
                    preparedMergeNew = _preparePendingTaskOutcomes(msg);
                }
                var appendedToHost = appendHostMessageSafely(host, msg, 'merge_new_message');
                if (!appendedToHost) return createdVisibleBubble;
                _commitPreparedTaskOutcomes(preparedMergeNew);

                var ref = createVirtualBubbleRef(msgId);
                ref._stableTime = timeStr;
                _state.activeBubble = ref;
                _state.turnBubbles.push(ref);
                createdVisibleBubble = true;
                markAssistantVisibleResponseForAchievement();
            } else {
                _state.activeBubble = null;
            }

        // ---------- assistant + merge 模式 + 段内续写 ----------
        } else if (sender === 'assistant' && isMergeMessagesEnabled()) {
            // 场景 A: 本段尚无气泡（每个 startNewSegment 都已把
            // turnBubbles 清空 + activeBubble 置 null，
            // 所以两个判断等价；保留 length===0 作为主条件与历史代码对齐）。
            if (!_state.turnBubbles || _state.turnBubbles.length === 0) {
                if (cleanText.trim() && host) {
                    var newId = nextReactMessageId('assistant');
                    var newTime = getCurrentTimeString();
                    var newMsg = buildMessage(newId, 'assistant', getCurrentAssistantName(), newTime, cleanText, 'streaming');
                    var preparedMergeCont = null;
                    if (newMsg) {
                        _applySpokenStreamTextToMessageObject(newMsg);
                        preparedMergeCont = _preparePendingTaskOutcomes(newMsg);
                    }
                    var appendedToHost = appendHostMessageSafely(host, newMsg, 'merge_continuation_first_visible');
                    if (!appendedToHost) return createdVisibleBubble;
                    _commitPreparedTaskOutcomes(preparedMergeCont);

                    var newRef = createVirtualBubbleRef(newId);
                    newRef._stableTime = newTime;
                    _state.activeBubble = newRef;
                    if (!Array.isArray(_state.turnBubbles)) _state.turnBubbles = [];
                    _state.turnBubbles.push(newRef);
                    createdVisibleBubble = true;
                    markAssistantVisibleResponseForAchievement();
                } else {
                    _state.activeBubble = null;
                }
            }
            // 场景 B: 气泡已存在，追加更新（fullText 是 per-segment
            // 累积，已在 startNewSegment 处重置过，不需要再 slice）。
            else if (_state.activeBubble && host) {
                var existingId = _state.activeBubble.dataset.reactChatMessageId;
                var stableTime = _state.activeBubble._stableTime || getCurrentTimeString();
                var updatedMsg = buildMessage(existingId, 'assistant', getCurrentAssistantName(), stableTime, streamingText, 'streaming');
                if (updatedMsg) {
                    var preservedMerged = _prepareMergedTaskOutcomeBlocks(existingId, updatedMsg.turnId, updatedMsg.blocks);
                    const mergePatch: Partial<ChatMessage> = {
                        author: updatedMsg.author,
                        time: updatedMsg.time,
                        avatarUrl: updatedMsg.avatarUrl,
                        blocks: preservedMerged.blocks,
                        status: 'streaming'
                    };
                    _applySpokenStreamTextToMessageObject(mergePatch);
                    if (_updateHostMessageSafely(host, existingId, mergePatch, { streamText: true, pendingMusicCommand: _state.pendingMusicCommand })) {
                        _commitPreparedTaskOutcomes(preservedMerged.prepared);
                    }
                }
            }

        // ---------- user 消息 / 其他 ----------
        } else {
            if (!options.skipReactSync && host) {
                const role = sender === 'user' ? 'user' : 'assistant';
                var author = sender === 'user' ? getCurrentUserName() : getCurrentAssistantName();
                var userId = nextReactMessageId(role);
                var cleanedText = (text || '').replace(/\[play_music:[^\]]*(\]|$)/g, '');
                var userMsg = buildMessage(userId, role, author, getCurrentTimeString(), cleanedText, 'sent');
                if (userMsg) host.appendMessage(userMsg);
            }

            if (sender === 'assistant') {
                var gemRef = createVirtualBubbleRef(nextReactMessageId('assistant'));
                _state.activeBubble = gemRef;
                _state.turnBubbles.push(gemRef);
                createdVisibleBubble = true;
                markAssistantVisibleResponseForAchievement();
            }
        }

        if (sender === 'assistant') {
            _notifySubscribers({ type: 'chunk', sender: sender, isNewMessage: !!isNewMessage, createdVisibleBubble: createdVisibleBubble });
        }
        return createdVisibleBubble;
    }

    // ======================== AssistantTurnPipeline 受控写入口 ========================

    function beginTurn(opts?: BeginOptions) {
        opts = opts || {};
        if (opts.discardPending === true) {
            _state.isProcessingQueue = false;
            _state.processingOwner = null;
            _state.queue = [];
        } else {
            // 若同步刷出期间订阅者重入调用了 reset()/beginTurn()，保留订阅者建立的新状态，
            // 显式返回 null 告知外层调用方本次 beginTurn 已被抢占，绝不静默覆盖。
            var beginFlushRes = _flushPendingRealisticQueue();
            if (beginFlushRes.invalidated) {
                return null;
            }
        }
        var nextTurnId = opts.turnId ? String(opts.turnId).trim() : ('turn-' + Date.now() + '-' + (++_turnSeq));
        var nextRequestId = opts.requestId ? String(opts.requestId).trim() : null;
        _suspendedSwitchSnapshot = null;
        _state.version += 1;
        _state.resetEpoch += 1;
        _state.turnVersionFresh = true;
        _state.syncFlushTokens = [];
        _cancelDrainWaiters();
        _state.turnId = nextTurnId;
        _state.requestId = nextRequestId;
        _state.fullText = '';
        _state.spokenText = '';
        _state.spokenSplit = false;
        _state.spokenAwaitingBubble = false;
        _state.buffer = '';
        _state.pendingMusicCommand = '';
        _state.isStructured = false;
        _state.structuredStreaming = false;
        _state.endSealed = false;
        _state.activeBubble = null;
        _state.turnBubbles = [];
        _state.turnAttachments = [];
        _state.queue = [];
        _state.isProcessingQueue = false;
        _state.processingOwner = null;
        _state.lastBubbleTime = 0;
        beginCompactCaptionSegment();
        if (typeof window.beginSubtitleTurn === 'function') {
            window.beginSubtitleTurn();
        }
        _notifySubscribers({
            type: 'turn-begin',
            turnId: nextTurnId,
            requestId: nextRequestId,
            source: opts.source || ''
        });
        return nextTurnId;
    }

    function _resolveAndValidateExplicitTurnId(candidates: Array<string | undefined>) {
        var explicitTurnId = '';
        for (var i = 0; i < candidates.length; i++) {
            var raw = candidates[i];
            if (raw === undefined || raw === null) continue;
            var normalized = String(raw).trim();
            if (!normalized) continue;
            if (explicitTurnId && normalized !== explicitTurnId) {
                return { valid: false, turnId: '' };
            }
            explicitTurnId = normalized;
        }
        if (explicitTurnId && _state.turnId !== explicitTurnId) {
            return { valid: false, turnId: '' };
        }
        return { valid: true, turnId: explicitTurnId };
    }

    function ingestTextChunk(text: string, opts?: IngestOptions) {
        opts = opts || {};
        if (opts.version !== undefined && opts.version !== _state.version) {
            return false;
        }
        var nestedOptions = opts.options || {};
        var turnCheck = _resolveAndValidateExplicitTurnId([
            opts.turnId,
            opts.turn_id,
            nestedOptions.turnId,
            nestedOptions.turn_id
        ]);
        if (!turnCheck.valid) {
            return false;
        }
        var explicitTurnId = turnCheck.turnId;
        var sender = opts.sender !== undefined ? opts.sender : 'assistant';
        var isNewMessage = opts.isNewMessage !== undefined ? opts.isNewMessage : false;
        var mergedOptions = Object.assign({}, nestedOptions);
        if (explicitTurnId) {
            mergedOptions.turnId = explicitTurnId;
            mergedOptions.turn_id = explicitTurnId;
        }
        return appendMessage(text, sender, isNewMessage, mergedOptions);
    }

    function ingestSpokenStreamText(text: string, turnId?: string, opts?: IngestOptions) {
        opts = opts || {};
        if (opts.version !== undefined && opts.version !== _state.version) {
            return false;
        }
        var turnCheck = _resolveAndValidateExplicitTurnId([
            turnId,
            opts.turnId,
            opts.turn_id
        ]);
        if (!turnCheck.valid) {
            return false;
        }
        var explicitTurnId = turnCheck.turnId;
        var isNewMessage = opts.isNewMessage === true;
        var applied = false;
        appendMessage(text, 'assistant', isNewMessage, {
            ui_enabled: false,
            tts_enabled: true,
            tts_cutover: opts.ttsCutover === true,
            turn_id: explicitTurnId || undefined,
            _onSpokenApplied: function () { applied = true; }
        });
        return applied;
    }

    function sealTurnEnd(turnId?: string | TurnOptions, opts?: TurnOptions) {
        var explicitTurnIdRaw = turnId;
        var options = opts;
        if (turnId && typeof turnId === 'object') {
            options = turnId;
            explicitTurnIdRaw = options.turnId !== undefined ? options.turnId : options.turn_id;
        }
        options = options || {};
        if (options.version !== undefined && options.version !== _state.version) {
            return false;
        }
        var explicitTurnId = (explicitTurnIdRaw !== undefined && explicitTurnIdRaw !== null && String(explicitTurnIdRaw).trim())
            ? String(explicitTurnIdRaw).trim()
            : '';
        if (explicitTurnId && _state.turnId !== explicitTurnId) {
            return false;
        }
        var resolvedTurnId = explicitTurnId || getCurrentAssistantTurnId();
        var bubblesToFinalize = Array.isArray(_state.turnBubbles) ? _state.turnBubbles.slice() : [];
        if (_state.activeBubble && bubblesToFinalize.indexOf(_state.activeBubble) === -1) {
            bubblesToFinalize.push(_state.activeBubble);
        }
        for (var bi = 0; bi < bubblesToFinalize.length; bi++) {
            try {
                _finalizeStreamingBubble(bubblesToFinalize[bi]);
            } catch (_) { /* keep turn-end sealing & cleanup resilient */ }
        }
        _settleCaption(true);
        _state.endSealed = true;
        _state.turnVersionFresh = false;
        _state.pendingMusicCommand = '';
        if (_state.structuredStreaming) {
            _state.buffer = '';
            _state.structuredStreaming = false;
        } else {
            var rest = typeof _state.buffer === 'string'
                ? _state.buffer.replace(/\[play_music:[^\]]*(\]|$)/g, '')
                : '';
            _state.buffer = '';
            var trimmed = rest.replace(/^\s+/, '').replace(/\s+$/, '');
            if (trimmed) {
                if (!Array.isArray(_state.queue)) _state.queue = [];
                _state.queue.push(createRealisticQueueItem(trimmed, resolvedTurnId || null));
                processRealisticQueue(_state.version || 0);
            }
        }
        _maybeResolveDrainedWaiters();
        _notifySubscribers({
            type: 'turn-sealed',
            turnId: resolvedTurnId || null
        });
        return true;
    }

    function flushNow() {
        var res = _flushPendingRealisticQueue();
        if (res.completed && res.allRetained) {
            _notifySubscribers({ type: 'flush', reason: 'manual' });
            return true;
        }
        return false;
    }

    function getVersion() {
        return _state.version;
    }

    function getActiveBubble() {
        return _state.activeBubble;
    }

    function getTurnBubbles() {
        return Array.isArray(_state.turnBubbles) ? _state.turnBubbles.slice() : [];
    }

    function getTurnAttachments() {
        return Array.isArray(_state.turnAttachments) ? _state.turnAttachments.slice() : [];
    }

    function hasPendingOutputBacklog() {
        if (_state.isProcessingQueue) return true;
        if (Array.isArray(_state.queue) && _state.queue.length > 0) return true;
        return typeof _state.buffer === 'string' && _state.buffer.trim().length > 0;
    }

    function hasActiveTurnState() {
        return Boolean(
            _state.activeBubble
            || _state.fullText
            || _state.spokenText
            || _state.endSealed
            || _state.turnId
            || (Array.isArray(_state.turnBubbles) && _state.turnBubbles.length > 0)
            || (Array.isArray(_state.turnAttachments) && _state.turnAttachments.length > 0)
        );
    }

    function setTurnId(turnId: string | null) {
        var prev = _state.turnId;
        var next = (turnId !== undefined && turnId !== null && String(turnId).trim())
            ? String(turnId).trim()
            : null;
        _suspendedSwitchSnapshot = null;
        _state.turnId = next;
        if (next !== prev) {
            _cancelDrainWaiters(function (w) {
                return Boolean(w.turnId && w.turnId !== next);
            });
            _notifySubscribers({ type: 'turn-id', turnId: next });
        }
        return next;
    }

    function clearPendingMusicCommand() {
        if (_state.pendingMusicCommand === '') return;
        _state.pendingMusicCommand = '';
        _notifySubscribers({ type: 'clear-pending-music' });
    }

    function clearActiveBubble() {
        if (_state.activeBubble === null) return;
        _state.activeBubble = null;
        _notifySubscribers({ type: 'clear-active-bubble' });
    }

    function setTurnBubbles(bubbles: TrackedBubble[]) {
        _state.turnBubbles = Array.isArray(bubbles) ? bubbles.slice() : [];
        _notifySubscribers({ type: 'set-turn-bubbles' });
    }

    function clearSpokenState() {
        var changed = Boolean(_state.spokenText || _state.spokenSplit || _state.spokenAwaitingBubble);
        _state.spokenText = '';
        _state.spokenSplit = false;
        _state.spokenAwaitingBubble = false;
        if (changed) {
            _notifySubscribers({ type: 'clear-spoken-state' });
        }
    }

    function flushAndSealTurnEnd(explicitTurnId?: string) {
        var resolvedTurnId = (explicitTurnId !== undefined && explicitTurnId !== null && String(explicitTurnId).trim())
            ? String(explicitTurnId).trim()
            : getCurrentAssistantTurnId();
        var bubblesToFinalize = Array.isArray(_state.turnBubbles) ? _state.turnBubbles.slice() : [];
        if (_state.activeBubble && bubblesToFinalize.indexOf(_state.activeBubble) === -1) {
            bubblesToFinalize.push(_state.activeBubble);
        }
        for (var bi = 0; bi < bubblesToFinalize.length; bi++) {
            try {
                _finalizeStreamingBubble(bubblesToFinalize[bi]);
            } catch (_) { /* keep turn-end sealing & cleanup resilient */ }
        }
        _settleCaption(true);
        _state.endSealed = true;
        _state.turnVersionFresh = false;
        _state.pendingMusicCommand = '';
        if (_state.structuredStreaming) {
            _state.buffer = '';
            _state.structuredStreaming = false;
        } else {
            var rest = typeof _state.buffer === 'string'
                ? _state.buffer.replace(/\[play_music:[^\]]*(\]|$)/g, '')
                : '';
            _state.buffer = '';
            var trimmed = rest.replace(/^\s+/, '').replace(/\s+$/, '');
            if (trimmed) {
                if (!Array.isArray(_state.queue)) _state.queue = [];
                _state.queue.push(createRealisticQueueItem(trimmed, resolvedTurnId || null));
                processRealisticQueue(_state.version || 0);
            }
        }
        _maybeResolveDrainedWaiters();
        _notifySubscribers({
            type: 'turn-sealed',
            turnId: resolvedTurnId || null
        });
        return true;
    }

    function flushAndSettleOnDisconnect(source?: string) {
        // Non-destructive settlement for transport disconnects (socket_close):
        // flush every already-received sentence and trailing buffer to chat
        // history with status 'sent' before stopping any sleeping realistic
        // queue worker, while preserving queued messages for an unmounted host.
        var startResetEpoch = _state.resetEpoch || 0;
        _suspendedSwitchSnapshot = null;
        _settleCaption(true);
        _state.endSealed = true;
        _state.turnVersionFresh = false;
        _state.pendingMusicCommand = '';

        var existingBubbles = Array.isArray(_state.turnBubbles)
            ? _state.turnBubbles.slice()
            : [];
        if (_state.activeBubble && existingBubbles.indexOf(_state.activeBubble) === -1) {
            existingBubbles.push(_state.activeBubble);
        }
        existingBubbles.forEach(function (bubble) {
            if (!bubble) return;
            try {
                _finalizeStreamingBubble(bubble);
            } catch (_) { /* keep disconnect settlement resilient */ }
        });

        if (_state.structuredStreaming) {
            _state.buffer = '';
            _state.structuredStreaming = false;
        } else {
            var rest = typeof _state.buffer === 'string'
                ? _state.buffer.replace(/\[play_music:[^\]]*(\]|$)/g, '')
                : '';
            _state.buffer = '';
            var trimmed = rest.replace(/^\s+/, '').replace(/\s+$/, '');
            if (trimmed) {
                if (!Array.isArray(_state.queue)) _state.queue = [];
                _state.queue.push(createRealisticQueueItem(trimmed, getCurrentAssistantTurnId() || null));
            }
        }

        // Flush BEFORE bumping _state.version so matching drain waiters resolve
        // as `{ drained: true, cancelled: false }` once received text is rendered.
        var flushResult = _flushPendingRealisticQueue({ suppressTurnStart: true });
        if ((flushResult && flushResult.invalidated) || (_state.resetEpoch || 0) !== startResetEpoch) {
            return;
        }

        var postFlushBubbles = Array.isArray(_state.turnBubbles)
            ? _state.turnBubbles.slice()
            : [];
        if (_state.activeBubble && postFlushBubbles.indexOf(_state.activeBubble) === -1) {
            postFlushBubbles.push(_state.activeBubble);
        }
        postFlushBubbles.forEach(function (bubble) {
            if (!bubble) return;
            try {
                _finalizeStreamingBubble(bubble);
            } catch (_) { /* keep disconnect settlement resilient */ }
        });

        // Bump version after flush so any sleeping processRealisticQueue worker
        // exits immediately upon waking without duplicating already-flushed text.
        _state.version += 1;
        _state.syncFlushTokens = [];
        _state.queue = [];
        _state.buffer = '';
        _state.fullText = '';
        _state.spokenText = '';
        _state.spokenSplit = false;
        _state.spokenAwaitingBubble = false;
        _state.pendingMusicCommand = '';
        _state.structuredStreaming = false;
        _state.isProcessingQueue = false;
        _state.processingOwner = null;
        _state.activeBubble = null;
        _state.turnBubbles = [];
        _state.endSealed = true;

        _cancelDrainWaiters();
        if (window.nekoReplyTail) window.nekoReplyTail.changed();
        _notifySubscribers({
            type: 'disconnect-settle',
            source: source ? String(source) : 'socket_close',
            version: _state.version
        });
    }

    function stopOutputOnSessionEnd(source?: string) {
        _suspendedSwitchSnapshot = null;
        _state.version += 1;
        _state.turnVersionFresh = false;
        _state.syncFlushTokens = [];
        _state.queue = [];
        _state.buffer = '';
        _state.fullText = '';
        _state.spokenText = '';
        _state.spokenSplit = false;
        _state.spokenAwaitingBubble = false;
        _state.pendingMusicCommand = '';
        _state.structuredStreaming = false;
        _state.isProcessingQueue = false;
        _state.processingOwner = null;
        _state.endSealed = true;

        var currentBubbles = Array.isArray(_state.turnBubbles)
            ? _state.turnBubbles.slice()
            : [];
        if (currentBubbles.length === 0 && _state.activeBubble) {
            currentBubbles = [_state.activeBubble];
        }
        const currentBubbleIds: string[] = [];
        currentBubbles.forEach(function (bubble) {
            if (!bubble) return;
            try {
                _finalizeStreamingBubble(bubble);
            } catch (_) { /* keep session-end cleanup resilient */ }
            var id = bubble.dataset && bubble.dataset.reactChatMessageId;
            if (id) currentBubbleIds.push(id);
        });
        if (currentBubbleIds.length > 0) {
            _clearPendingHostMessagesByIds(currentBubbleIds);
        }
        _state.activeBubble = null;
        _state.turnBubbles = [];

        _cancelDrainWaiters();
        if (window.nekoReplyTail) window.nekoReplyTail.changed();
        _notifySubscribers({
            type: 'session-end',
            source: source ? String(source) : '',
            version: _state.version
        });
    }

    function discardCurrentTurn() {
        _suspendedSwitchSnapshot = null;
        _state.turnId = null;
        _state.version += 1;
        _state.turnVersionFresh = false;
        _state.syncFlushTokens = [];
        _state.queue = [];
        _state.buffer = '';
        _state.pendingMusicCommand = '';
        _state.isProcessingQueue = false;
        _state.processingOwner = null;

        var hadTrackedBubbles = Array.isArray(_state.turnBubbles) && _state.turnBubbles.length > 0;
        if (hadTrackedBubbles) {
            const reactMessageIds: string[] = [];
            _state.turnBubbles.forEach(function (bubble) {
                var id = bubble && bubble.dataset && bubble.dataset.reactChatMessageId;
                if (id) reactMessageIds.push(id);
            });
            if (reactMessageIds.length > 0) {
                _clearPendingHostMessagesByIds(reactMessageIds);
                const host = getHost();
                if (host && typeof host.removeMessages === 'function') {
                    host.removeMessages(reactMessageIds);
                } else if (host && typeof host.removeMessage === 'function') {
                    reactMessageIds.forEach(function (id) {
                        host.removeMessage(id);
                    });
                }
            }
            _state.turnBubbles.forEach(function (bubble) {
                if (bubble && bubble.parentNode) {
                    bubble.parentNode.removeChild(bubble);
                }
            });
        }
        _state.turnBubbles = [];
        _state.activeBubble = null;

        if (Array.isArray(_state.turnAttachments) && _state.turnAttachments.length > 0) {
            _state.turnAttachments.forEach(function (attachment) {
                if (attachment && attachment.parentNode) {
                    attachment.parentNode.removeChild(attachment);
                }
            });
        }
        _state.turnAttachments = [];
        _state.fullText = '';
        _state.spokenText = '';
        _state.spokenSplit = false;
        _state.spokenAwaitingBubble = false;
        _state.isStructured = false;
        _state.structuredStreaming = false;
        _state.endSealed = false;
        _state.captionSegmentTurnId = '';
        _state.captionSegmentSeq = 0;
        _state.captionSegmentId = '';
        _state.captionSegmentsTurnId = '';
        _state.captionSegments = [];

        _syncCompactCaptionToHost(null);
        _cancelDrainWaiters();
        if (window.nekoReplyTail) window.nekoReplyTail.changed();
        _notifySubscribers({
            type: 'turn-discarded',
            version: _state.version
        });
        return { hadTrackedBubbles: hadTrackedBubbles };
    }

    function resetForRecordingStop() {
        _suspendedSwitchSnapshot = null;
        _state.activeBubble = null;
        _state.queue = [];
        _state.buffer = '';
        _state.fullText = '';
        _state.endSealed = false;
        _state.pendingMusicCommand = '';
        _state.version += 1;
        _state.turnVersionFresh = false;
        _state.syncFlushTokens = [];
        _state.turnBubbles = [];
        _state.isProcessingQueue = false;
        _state.processingOwner = null;

        _cancelDrainWaiters();
        if (window.nekoReplyTail) window.nekoReplyTail.changed();
        _notifySubscribers({
            type: 'recording-stop',
            version: _state.version
        });
    }

    function captureSwitchSnapshot(): SwitchSnapshot {
        var currentTurnId = _state.turnId ? String(_state.turnId) : null;
        var appState = window.appState;
        var capturedCaption = null;
        var captionGameSessionId = '';
        var captionRevokedByGameClose = Boolean(currentTurnId && _revokedGameCaptionTurnIds[currentTurnId] === true);
        var host = getHost();
        if (!captionRevokedByGameClose && currentTurnId && host && typeof host.getCompactCaption === 'function') {
            try {
                var hostCap = _cloneCompactCaptionSlice(host.getCompactCaption());
                if (hostCap && hostCap.turnId === currentTurnId) {
                    capturedCaption = hostCap;
                }
            } catch (_) {}
        } else if (!currentTurnId && host && typeof host.getCompactCaption === 'function') {
            try {
                var detachedCap = _cloneCompactCaptionSlice(host.getCompactCaption());
                if (detachedCap && detachedCap.isTurnEnded === true) {
                    var detachedTurnId = String(detachedCap.turnId || '').trim();
                    if (detachedTurnId && _revokedGameCaptionTurnIds[detachedTurnId] === true) {
                        captionRevokedByGameClose = true;
                    } else if (detachedTurnId) {
                        capturedCaption = detachedCap;
                    }
                }
            } catch (_) {}
        }
        if (currentTurnId && _activeTurnGameSessionTurnId === currentTurnId && _activeTurnGameSessionId) {
            captionGameSessionId = _activeTurnGameSessionId;
        } else if ((currentTurnId || capturedCaption) && host && typeof host.getCompactCaptionGameSessionId === 'function') {
            try {
                captionGameSessionId = String(host.getCompactCaptionGameSessionId() || '').trim();
            } catch (_) {}
        }
        if (!captionRevokedByGameClose
                && !capturedCaption
                && currentTurnId
                && _state.captionSegmentsTurnId === currentTurnId
                && Array.isArray(_state.captionSegments)
                && _state.captionSegments.length > 0) {
            capturedCaption = _cloneCompactCaptionSlice({
                turnId: currentTurnId,
                segmentId: _state.captionSegmentId || _state.captionSegments[_state.captionSegments.length - 1].segmentId,
                segments: _state.captionSegments,
                isEnded: Boolean(_state.endSealed),
                isTurnEnded: Boolean(_state.endSealed)
            });
        }
        return {
            turnId: currentTurnId,
            assistantTurnId: (appState && appState.assistantTurnId) ? String(appState.assistantTurnId) : null,
            assistantPendingTurnServerId: (appState && appState.assistantPendingTurnServerId)
                ? String(appState.assistantPendingTurnServerId)
                : null,
            assistantTurnAwaitingBubble: Boolean(appState && appState.assistantTurnAwaitingBubble),
            assistantTurnRequestId: (appState && appState.assistantTurnRequestId)
                ? String(appState.assistantTurnRequestId)
                : null,
            activeBubble: _state.activeBubble || null,
            fullText: typeof _state.fullText === 'string' ? _state.fullText : '',
            endSealed: Boolean(_state.endSealed),
            turnBubbles: Array.isArray(_state.turnBubbles) ? _state.turnBubbles.slice() : [],
            turnAttachments: Array.isArray(_state.turnAttachments) ? _state.turnAttachments.slice() : [],
            spokenText: typeof _state.spokenText === 'string' ? _state.spokenText : '',
            spokenSplit: Boolean(_state.spokenSplit),
            spokenAwaitingBubble: Boolean(_state.spokenAwaitingBubble),
            isStructured: Boolean(_state.isStructured),
            structuredStreaming: Boolean(_state.structuredStreaming),
            captionSegmentTurnId: typeof _state.captionSegmentTurnId === 'string' ? _state.captionSegmentTurnId : '',
            captionSegmentSeq: typeof _state.captionSegmentSeq === 'number' && !isNaN(_state.captionSegmentSeq)
                ? _state.captionSegmentSeq
                : 0,
            captionSegmentId: typeof _state.captionSegmentId === 'string' ? _state.captionSegmentId : '',
            captionGameSessionId: captionGameSessionId,
            captionGameRevocationEpoch: _gameCaptionRevocationEpoch,
            captionRevokedByGameClose: captionRevokedByGameClose,
            compactCaption: capturedCaption
        };
    }

    function _isSnapshotCaptionRevokedByGameClose(snapshot: SwitchSnapshot) {
        if (snapshot && snapshot.captionRevokedByGameClose === true) return true;
        var snapshotTurnId = (snapshot && snapshot.turnId)
            ? String(snapshot.turnId).trim()
            : ((snapshot && snapshot.compactCaption && snapshot.compactCaption.turnId)
                ? String(snapshot.compactCaption.turnId).trim()
                : '');
        if (snapshotTurnId && _revokedGameCaptionTurnIds[snapshotTurnId] === true) return true;
        var gameSessionId = (snapshot && snapshot.captionGameSessionId)
            ? String(snapshot.captionGameSessionId).trim()
            : '';
        if (!gameSessionId) return false;
        if (_closedGameSessionIds[gameSessionId] === true) return true;
        if (typeof snapshot.captionGameRevocationEpoch === 'number'
                && _gameCaptionRevocationEpoch > snapshot.captionGameRevocationEpoch) {
            return true;
        }
        var host = getHost();
        if (host && typeof host.isCompactCaptionGameSessionRevoked === 'function') {
            try {
                if (host.isCompactCaptionGameSessionRevoked(gameSessionId) === true) return true;
            } catch (_) {}
        }
        return false;
    }

    function _publishRestoredCompactCaption(
        snapshot: SwitchSnapshot,
        targetTurnId: string | null,
        fallbackText: string,
        fallbackEnded: boolean,
        fallbackSegmentId: string,
        updateLocalSegments: boolean,
        forceCompletedEndFlags?: boolean,
    ) {
        if (!targetTurnId || _isSnapshotCaptionRevokedByGameClose(snapshot)) {
            return false;
        }
        var restoredSlice = _cloneCompactCaptionSlice(snapshot.compactCaption);
        if (restoredSlice && restoredSlice.turnId === targetTurnId) {
            if (forceCompletedEndFlags) {
                restoredSlice.isEnded = true;
                restoredSlice.isTurnEnded = true;
            }
            if (updateLocalSegments && Array.isArray(restoredSlice.segments) && restoredSlice.segments.length > 0) {
                _state.captionSegmentsTurnId = targetTurnId;
                _state.captionSegments = restoredSlice.segments.map(function (seg) {
                    return { segmentId: seg.segmentId, text: seg.text, pauses: seg.pauses };
                });
            }
            var syncedToStore = _syncCompactCaptionToHost(restoredSlice);
            var replaySegments = (Array.isArray(restoredSlice.segments) && restoredSlice.segments.length > 0)
                ? restoredSlice.segments
                : [{ segmentId: restoredSlice.segmentId || fallbackSegmentId || '', text: restoredSlice.text }];
            for (var segIdx = 0; segIdx < replaySegments.length; segIdx += 1) {
                var isLastReplaySeg = segIdx === replaySegments.length - 1;
                const replayDetail: CaptionEvent = {
                    turnId: restoredSlice.turnId,
                    segmentId: replaySegments[segIdx].segmentId || '',
                    text: replaySegments[segIdx].text,
                    pauses: replaySegments[segIdx].pauses,
                    __syncedToStore: syncedToStore,
                    __replay: true
                };
                if (isLastReplaySeg) {
                    replayDetail.isEnded = Boolean(restoredSlice.isEnded);
                    replayDetail.isTurnEnded = Boolean(restoredSlice.isTurnEnded);
                }
                window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
                    detail: replayDetail
                }));
            }
            return true;
        }
        var fallbackParts = _splitCaption(fallbackText).map(function (part): CaptionPart {
            return Object.assign({}, part, { held: false });
        });
        var cleanFallbackText = _captionLine(fallbackParts).text
            || (fallbackEnded && fallbackParts.some(function (part) { return part.block; }) ? _writtenInChat() : '');
        if (!cleanFallbackText) {
            return false;
        }
        if (updateLocalSegments) {
            emitCompactCaptionUpdate(fallbackText, {
                isEnded: Boolean(fallbackEnded),
                isTurnEnded: Boolean(fallbackEnded),
                replay: true,
                final: Boolean(fallbackEnded)
            });
            return true;
        }
        var segId = fallbackSegmentId || (targetTurnId + ':s1');
        var fallbackSlice = {
            turnId: targetTurnId,
            segmentId: segId,
            text: cleanFallbackText,
            lastSegmentText: cleanFallbackText,
            segments: [{ segmentId: segId, text: cleanFallbackText }],
            isEnded: Boolean(fallbackEnded),
            isTurnEnded: Boolean(fallbackEnded)
        };
        var syncedFallback = _syncCompactCaptionToHost(fallbackSlice);
        window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
            detail: {
                turnId: targetTurnId,
                segmentId: segId,
                text: cleanFallbackText,
                isEnded: Boolean(fallbackEnded),
                isTurnEnded: Boolean(fallbackEnded),
                __syncedToStore: syncedFallback,
                __replay: true
            }
        }));
        return true;
    }

    function restoreSwitchSnapshot(snapshot: SwitchSnapshot, options?: { captionOnly?: boolean }) {
        if (!snapshot || typeof snapshot !== 'object') return false;
        if (hasActiveTurnState()) return false;
        var opts = options && typeof options === 'object' ? options : null;
        var captionOnly = Boolean(opts && opts.captionOnly === true);
        var appState = window.appState;
        var activeAppTurnId = (appState && appState.assistantTurnId)
            ? String(appState.assistantTurnId).trim()
            : '';
        if (activeAppTurnId && snapshot.turnId && activeAppTurnId !== snapshot.turnId) {
            return false;
        }
        if (captionOnly) {
            if (activeAppTurnId) return false;
            var hasCompletedCaption = snapshot.endSealed === true
                || Boolean(snapshot.compactCaption && snapshot.compactCaption.isTurnEnded === true);
            if (!hasCompletedCaption) return false;
            var completedTurnId = (snapshot.turnId ? String(snapshot.turnId).trim() : '')
                || (snapshot.compactCaption && snapshot.compactCaption.turnId
                    ? String(snapshot.compactCaption.turnId).trim()
                    : '');
            if (!completedTurnId) return false;
            var completedFallbackText = (typeof snapshot.spokenText === 'string' && snapshot.spokenText)
                ? snapshot.spokenText
                : (!snapshot.spokenSplit && typeof snapshot.fullText === 'string' ? snapshot.fullText : '');
            var completedSegmentId = typeof snapshot.captionSegmentId === 'string' ? snapshot.captionSegmentId : '';
            var captionRestored = _publishRestoredCompactCaption(
                snapshot,
                completedTurnId,
                completedFallbackText,
                true,
                completedSegmentId,
                false,
                true
            );
            if (!captionRestored) return false;
            _suspendedSwitchSnapshot = null;
            return true;
        }
        _suspendedSwitchSnapshot = null;
        _state.turnId = snapshot.turnId ? String(snapshot.turnId) : null;
        _state.activeBubble = snapshot.activeBubble || null;
        _state.fullText = typeof snapshot.fullText === 'string' ? snapshot.fullText : '';
        _state.endSealed = Boolean(snapshot.endSealed);
        _state.turnBubbles = Array.isArray(snapshot.turnBubbles) ? snapshot.turnBubbles.slice() : [];
        _state.turnAttachments = Array.isArray(snapshot.turnAttachments) ? snapshot.turnAttachments.slice() : [];
        _state.spokenText = typeof snapshot.spokenText === 'string' ? snapshot.spokenText : '';
        _state.spokenSplit = Boolean(snapshot.spokenSplit);
        _state.spokenAwaitingBubble = Boolean(snapshot.spokenAwaitingBubble);
        _state.isStructured = Boolean(snapshot.isStructured);
        _state.structuredStreaming = Boolean(snapshot.structuredStreaming);
        _state.captionSegmentTurnId = typeof snapshot.captionSegmentTurnId === 'string' ? snapshot.captionSegmentTurnId : '';
        _state.captionSegmentSeq = typeof snapshot.captionSegmentSeq === 'number' && !isNaN(snapshot.captionSegmentSeq)
            ? snapshot.captionSegmentSeq
            : 0;
        _state.captionSegmentId = typeof snapshot.captionSegmentId === 'string' ? snapshot.captionSegmentId : '';
        _state.captionSegmentsTurnId = '';
        _state.captionSegments = [];

        // Restore appState turn lifecycle IDs cleared by emitAssistantSpeechCancel so
        // unsealed continuation frames followed by a normal `turn end` still resolve
        // the lifecycle ID and emit `neko-assistant-turn-end`. Never resurrect lifecycle
        // flags for already-sealed/completed turns or clobber a mismatched pipeline turn.
        if (!_state.endSealed
                && appState
                && !appState.assistantTurnId
                && !appState.assistantPendingTurnServerId
                && !appState.assistantTurnAwaitingBubble) {
            var snapshotAppTurnId = snapshot.assistantTurnId ? String(snapshot.assistantTurnId) : '';
            var turnIdMatches = !(_state.turnId && snapshotAppTurnId && snapshotAppTurnId !== _state.turnId);
            var restoredAppTurnId = turnIdMatches
                ? (snapshotAppTurnId || _state.turnId || null)
                : (_state.turnId || null);
            var alreadyCompleted = !!(
                restoredAppTurnId
                && (appState.assistantTurnCompletedId === restoredAppTurnId
                    || appState.assistantTurnSettledId === restoredAppTurnId)
            );
            if (!alreadyCompleted) {
                if (restoredAppTurnId) {
                    appState.assistantTurnId = restoredAppTurnId;
                }
                if (turnIdMatches && snapshot.assistantPendingTurnServerId) {
                    appState.assistantPendingTurnServerId = String(snapshot.assistantPendingTurnServerId);
                }
                if (turnIdMatches && snapshot.assistantTurnAwaitingBubble) {
                    appState.assistantTurnAwaitingBubble = true;
                }
                if (turnIdMatches && !appState.assistantTurnRequestId && snapshot.assistantTurnRequestId) {
                    appState.assistantTurnRequestId = String(snapshot.assistantTurnRequestId);
                }
            }
        }

        // Restore full compact caption slice (including earlier segments and end flags)
        // when captured, falling back to current-segment text for minimal snapshots.
        // Skip caption re-publication if the snapshot came from a mirrored minigame
        // whose window closed between snapshot capture and rollback.
        var restoredCaptionText = _state.spokenText || (!_state.spokenSplit ? _state.fullText : '');
        var hasDetachedCompletedCaption = Boolean(
            !_state.turnId
            && snapshot.compactCaption
            && snapshot.compactCaption.isTurnEnded === true
            && snapshot.compactCaption.turnId
        );
        _publishRestoredCompactCaption(
            snapshot,
            _state.turnId || (hasDetachedCompletedCaption && snapshot.compactCaption ? String(snapshot.compactCaption.turnId).trim() : ''),
            hasDetachedCompletedCaption ? '' : restoredCaptionText,
            hasDetachedCompletedCaption ? true : _state.endSealed,
            _state.captionSegmentId || '',
            !hasDetachedCompletedCaption,
            hasDetachedCompletedCaption
        );
        _notifySubscribers({
            type: 'switch-rollback-restored',
            turnId: _state.turnId
        });
        return true;
    }

    function getPendingDrainWaiterCount() {
        return _drainWaiters.length;
    }

    // ======================== setReactMessageStatus（覆盖） ========================

    function _resolveBubbleMessageStatus(element: TrackedBubble) {
        if (!element || !element.dataset) return '';
        if (typeof element.dataset.reactChatMessageStatus === 'string' && element.dataset.reactChatMessageStatus) {
            return element.dataset.reactChatMessageStatus;
        }
        var messageId = element.dataset.reactChatMessageId;
        if (!messageId) return '';
        try {
            var found = _findMessageById(messageId);
            if (found && found.message && typeof found.message.status === 'string' && found.message.status) {
                return found.message.status;
            }
        } catch (_) {}
        return '';
    }

    function _finalizeStreamingBubble(element: TrackedBubble | null) {
        if (!element) return;
        var currentStatus = _resolveBubbleMessageStatus(element);
        if (currentStatus && currentStatus !== 'streaming') {
            return;
        }
        setReactMessageStatus(element, 'assistant', 'sent');
    }

    function setReactMessageStatus(element: TrackedBubble, _role: Role, status: MessageStatus) {
        var host = getHost();
        var messageId = element && element.dataset && element.dataset.reactChatMessageId;
        if (!messageId) return;
        if (!host || typeof host.updateMessage !== 'function') {
            // host 未挂载时消息还在待发队列里，就地改写；否则 turn end 的
            // 状态更新会静默丢失（Codex P2）。
            _patchPendingHostMessage(messageId, { status: status });
            if (element.dataset && typeof status === 'string') {
                element.dataset.reactChatMessageStatus = status;
            }
            return;
        }
        // host 刚挂载但待发队列尚未重放时，真实 host.updateMessage 会显式返回 null；
        // 仅在严格 === null 时补写待发队列，兼容只记录调用并返回 undefined 的测试桩。
        var updated = host.updateMessage(messageId, { status: status });
        if (updated === null) {
            _patchPendingHostMessage(messageId, { status: status });
        }
        if (element.dataset && typeof status === 'string') {
            element.dataset.reactChatMessageStatus = status;
        }
    }

    // ======================== appendReactUserMessage（覆盖） ========================

    function appendReactUserMessage(payload?: UserMessage) {
        var host = getHost();
        if (!host || typeof host.appendMessage !== 'function') return null;

        payload = payload || {};
        var text = String(payload.text || '').trim();
        var imageUrls = Array.isArray(payload.imageUrls) ? payload.imageUrls.filter(Boolean) : [];
        if (!text && imageUrls.length === 0) return null;

        var author = getCurrentUserName();
        const blocks: MessageBlock[] = [];

        if (text) {
            blocks.push({ type: 'text', text: text });
        }

        imageUrls.forEach(function (url, index) {
            var translatedAlt = window.t ? window.t('chat.pendingImageAlt', { index: index + 1 }) : '';
            blocks.push({
                type: 'image',
                url: String(url),
                alt: (typeof translatedAlt === 'string' && translatedAlt ? translatedAlt : '\u56FE\u7247 ' + (index + 1))
            });
        });

        return host.appendMessage({
            id: payload.id ? String(payload.id) : nextReactMessageId('user'),
            role: 'user',
            author: author,
            time: payload.time ? String(payload.time) : getCurrentTimeString(),
            createdAt: Date.now(),
            avatarLabel: String(author).trim().slice(0, 1).toUpperCase(),
            blocks: blocks,
            status: payload.status || 'sent'
        });
    }

    function appendReactHtmlCard(block: HtmlCard) {
        if (!block.cardId || !block.pluginId || !block.targetLanlan) return false;
        var host = getHost();
        var id = 'plugin-card-' + encodeURIComponent(block.pluginId) + ':' + encodeURIComponent(block.cardId);
        var messages = host && typeof host.getState === 'function' ? host.getState().messages : [];
        var existing = (messages || []).find(function (message) { return message.id === id; });
        var pending = _pendingHostMessages.find(function (message) { return message.id === id; });
        existing = existing || pending;
        // An update cannot resurrect an evicted card or one from a previous chat.
        if (block.operation === 'update' && !existing) return false;
        var previous = existing && existing.blocks[0];
        var card = Object.assign({ html: '', css: '', summary: '', actions: {} }, previous || {}, block);
        delete card.operation;
        const message: ChatMessage = {
            ...existing,
            id: id, role: 'system', author: block.pluginId,
            time: existing ? existing.time : getCurrentTimeString(),
            createdAt: existing ? existing.createdAt : Date.now(),
            blocks: [card], status: 'sent'
        };
        if (pending) {
            Object.assign(pending, message);
            _tryFlushPendingHostMessages();
        } else if (existing && host && typeof host.updateMessage === 'function') {
            host.updateMessage(id, { blocks: [card] });
        } else if (host && typeof host.appendMessage === 'function') {
            _tryFlushPendingHostMessages();
            if (!appendHostMessageSafely(host, message, 'plugin_html_card')) return false;
        } else {
            _queuePendingHostMessage(message);
            _tryFlushPendingHostMessages();
        }
        return true;
    }

    function appendReactChatBlocks(payload: ChatBlocksPayload, tailPlacement?: TailPlacement) {
        // In Electron multi-window mode the Pet window ('/') owns the raw
        // WebSocket and forwards frames to /chat and /chat_full mirrors while
        // never opening its own React chat overlay. Skip appending here on the
        // Pet window so image cards never duplicate or fetch media off-screen.
        if (window.__NEKO_MULTI_WINDOW__ === true
                && !/^\/chat(?:_full)?(?:\/|$)/.test((window.location && window.location.pathname) || '')) {
            return false;
        }
        if (payload && payload.reply_tail && !tailPlacement) {
            return !!(window.nekoReplyTail && window.nekoReplyTail.enqueue(payload));
        }
        var host = getHost();
        var blocks = structuredBlocksFrom(payload && payload.blocks);
        var cardHandled = false;
        blocks = blocks.filter(function (block) {
            if (block.type !== 'html_card') return true;
            cardHandled = appendReactHtmlCard(block) || cardHandled;
            return false;
        });
        if (blocks.length === 0) {
            return cardHandled;
        }
        // SYSTEM, not assistant. Plugin content is neither the character
        // speaking nor the user typing, and either identity is a claim the
        // reader cannot check: an assistant bubble she has no memory of (blind
        // never reaches the model), or a user bubble nobody wrote. A plugin may
        // still phrase its text in her voice — the label says where it came
        // from, it does not rewrite the words.
        var meta = payload && payload.metadata ? payload.metadata : {};
        var sourceName = typeof meta.source_name === 'string' ? meta.source_name.trim() : '';
        var sourceKind = typeof meta.source === 'string' && meta.source ? meta.source : 'plugin';
        var requestId = payload && payload.request_id ? String(payload.request_id).trim() : '';
        var messageId = '';
        if (sourceKind === 'task_agent' && requestId && !tailPlacement) {
            messageId = requestId.indexOf('task-media:') === 0
                ? requestId
                : 'task-media-' + requestId;
            var hostMessages = host && typeof host.getState === 'function'
                ? ((host.getState() && host.getState().messages) || [])
                : [];
            var existingHostMsg = hostMessages.find(function (m) { return m && m.id === messageId; });
            if (existingHostMsg) {
                if (host && typeof host.updateMessage === 'function') {
                    host.updateMessage(messageId, { blocks: blocks });
                }
                return true;
            }
            var pendingMsg = _pendingHostMessages.find(function (m) { return m && m.id === messageId; });
            if (pendingMsg) {
                pendingMsg.blocks = blocks;
                _tryFlushPendingHostMessages();
                return true;
            }
        } else {
            var messageIdPrefix = requestId
                ? 'plugin-blocks-' + requestId
                : 'plugin-blocks';
            messageId = nextReactMessageId(messageIdPrefix);
        }
        const message: ChatMessage = {
            id: messageId,
            role: 'system',
            // The schema requires a NON-EMPTY author, so neither undefined nor
            // "" renders at all — the push would be dropped in validation.
            // Fall back to the source kind (plugin / cu / browser / system),
            // which the host always resolves, so every bubble carries a label
            // rather than some carrying none.
            author: sourceName || sourceKind,
            time: getCurrentTimeString(),
            createdAt: Date.now(),
            blocks: blocks,
            status: 'sent'
        };
        if (tailPlacement) {
            message.id = tailPlacement.id;
            message.sortKey = tailPlacement.sortKey;
            message.createdAt = tailPlacement.createdAt;
        }
        if (host && typeof host.appendMessage === 'function') {
            _tryFlushPendingHostMessages();
            if (!appendHostMessageSafely(host, message, 'plugin_chat_blocks')) {
                return false;
            }
            // Deliberately NOT markAssistantVisibleResponseForAchievement:
            // the assistant did not respond, a plugin posted.
        } else {
            console.warn('[ChatAdapter] host not ready, queuing plugin chat blocks', message.id);
            _queuePendingHostMessage(message);
            _tryFlushPendingHostMessages();
        }
        return true;
    }

    // ======================== appendReactTopicHint（深话题预告气泡） ========================

    // Frontend-only teaser shown right before a proactive deep-topic opener.
    // Backend sends a `topic_hint` WS frame that never touches the sync queue /
    // chat memory, so this bubble is display-only and never re-enters LLM
    // context. Rendered by react-neko-chat's dedicated TopicHintBubble.
    function topicHintMessageId(turnId: string) {
        // Deterministic id keyed on the turn so a later cancel_topic_hint frame
        // can remove exactly this teaser. Falls back to an auto id when no turn
        // is supplied (then it just can't be cancelled, which is fine).
        var tid = String(turnId || '').trim();
        return tid ? 'topic-hint-' + tid : nextReactMessageId('topic-hint');
    }

    function appendReactTopicHint(author: string, turnId: string) {
        var host = getHost();
        if (!host || typeof host.appendMessage !== 'function') return null;

        // Trim BEFORE falling back: a whitespace-only author must yield the
        // assistant name, not an empty bubble.
        var name = String(author || '').trim() || String(getCurrentAssistantName() || '').trim();
        if (!name) return null;

        return host.appendMessage({
            id: topicHintMessageId(turnId),
            role: 'system',
            author: name,
            time: getCurrentTimeString(),
            createdAt: Date.now(),
            turnId: String(turnId || '').trim() || undefined,
            blocks: [{ type: 'topic-hint', author: name }]
        });
    }

    // Retract a previously shown teaser when its opener failed before producing
    // any output (backend send_cancel_topic_hint). No-op if it was never shown.
    function removeReactTopicHint(turnId: string) {
        var host = getHost();
        if (!host || typeof host.removeMessage !== 'function') return;
        var tid = String(turnId || '').trim();
        if (!tid) return;
        host.removeMessage('topic-hint-' + tid);
    }

    // ======================== task_outcome 伴随卡投递生命周期 & 使魔详文桥接 ========================

    var _STAGED_TASK_OUTCOME_MAX = 64;
    var _COMMITTED_DELIVERY_MAX = 200;
    let _stagedTaskOutcomes: Record<string, PendingOutcome & { stagedAt: number }> = {};
    let _stagedTaskOutcomeOrder: string[] = [];
    let _pendingAttachByTurnId: Record<string, PendingOutcome[]> = {};
    let _committedDeliveryIds: Record<string, boolean> = {};
    let _committedDeliveryOrder: string[] = [];
    let _standaloneRetryCounts: Record<string, number> = {};
    let _standaloneRetryTimers: Record<string, ReturnType<typeof setTimeout>> = {};
    var _STANDALONE_RETRY_MAX = 3;
    var _STANDALONE_RETRY_DELAY_MS = 250;
    let _powerDetailBridgeBoundHost: MaybeHost = null;

    function _isPetWindowInMultiWindowMode() {
        return window.__NEKO_MULTI_WINDOW__ === true
            && !/^\/chat(?:_full)?(?:\/|$)/.test((window.location && window.location.pathname) || '');
    }

    function _clearStandaloneRetry(deliveryId: string) {
        if (!deliveryId) return;
        if (_standaloneRetryTimers[deliveryId]) {
            clearTimeout(_standaloneRetryTimers[deliveryId]);
            delete _standaloneRetryTimers[deliveryId];
        }
        delete _standaloneRetryCounts[deliveryId];
    }

    function _clearTaskOutcomeQueues() {
        Object.keys(_standaloneRetryTimers).forEach(function (id) {
            clearTimeout(_standaloneRetryTimers[id]);
        });
        _stagedTaskOutcomes = {};
        _stagedTaskOutcomeOrder = [];
        _pendingAttachByTurnId = {};
        _committedDeliveryIds = {};
        _committedDeliveryOrder = [];
        _standaloneRetryCounts = {};
        _standaloneRetryTimers = {};
    }

    function _rememberCommittedDelivery(deliveryId: string) {
        if (!deliveryId || _committedDeliveryIds[deliveryId]) return;
        _clearStandaloneRetry(deliveryId);
        _committedDeliveryIds[deliveryId] = true;
        _committedDeliveryOrder.push(deliveryId);
        while (_committedDeliveryOrder.length > _COMMITTED_DELIVERY_MAX) {
            var evicted = _committedDeliveryOrder.shift();
            if (evicted) delete _committedDeliveryIds[evicted];
        }
    }

    function _forgetCommittedDelivery(deliveryId: string) {
        if (!deliveryId) return;
        delete _committedDeliveryIds[deliveryId];
        var idx = _committedDeliveryOrder.indexOf(deliveryId);
        if (idx >= 0) _committedDeliveryOrder.splice(idx, 1);
    }

    function _recordPendingMessageOutcomes(message: QueuedMessage, entries: OutcomeReceipt[] | null | undefined) {
        if (!message || typeof message !== 'object' || !Array.isArray(entries) || entries.length === 0) return;
        var existing = Array.isArray(message._nekoCommittedOutcomes)
            ? message._nekoCommittedOutcomes.slice()
            : [];
        for (var i = 0; i < entries.length; i++) {
            var entry = entries[i];
            if (!entry || !entry.deliveryId || !entry.block) continue;
            var already = existing.some(function (item) {
                return item && item.deliveryId === entry.deliveryId;
            });
            if (!already) {
                existing.push({
                    deliveryId: entry.deliveryId,
                    turnId: entry.turnId ? String(entry.turnId) : '',
                    block: entry.block
                });
            }
        }
        if (existing.length === 0) return;
        try {
            Object.defineProperty(message, '_nekoCommittedOutcomes', {
                value: existing,
                writable: true,
                configurable: true,
                enumerable: false
            });
        } catch (_) {
            message._nekoCommittedOutcomes = existing;
        }
    }

    function _restoreDroppedPendingMessageOutcomes(droppedMsg: QueuedMessage) {
        if (!droppedMsg || typeof droppedMsg !== 'object') return;
        var outcomes = Array.isArray(droppedMsg._nekoCommittedOutcomes)
            ? droppedMsg._nekoCommittedOutcomes
            : [];
        if (outcomes.length === 0 && typeof droppedMsg.id === 'string' && droppedMsg.id.indexOf('task-outcome-') === 0) {
            var fallbackDeliveryId = droppedMsg.id.slice('task-outcome-'.length);
            var fallbackBlock = Array.isArray(droppedMsg.blocks)
                ? droppedMsg.blocks.find(function (b) { return b && b.type === 'task_outcome'; })
                : null;
            if (fallbackDeliveryId && fallbackBlock) {
                outcomes = [{ deliveryId: fallbackDeliveryId, turnId: '', block: fallbackBlock }];
            }
        }
        for (var i = 0; i < outcomes.length; i++) {
            var item = outcomes[i];
            if (!item || !item.deliveryId || !item.block) continue;
            _forgetCommittedDelivery(item.deliveryId);
            if (item.turnId) {
                _pendingAttachByTurnId[item.turnId] = _pendingAttachByTurnId[item.turnId] || [];
                var exists = _pendingAttachByTurnId[item.turnId].some(function (entry) {
                    return entry && entry.deliveryId === item.deliveryId;
                });
                if (!exists) {
                    _pendingAttachByTurnId[item.turnId].push({
                        deliveryId: item.deliveryId,
                        block: item.block
                    });
                }
            } else {
                _storeStagedOutcome(item.deliveryId, item.block);
            }
        }
        droppedMsg._nekoCommittedOutcomes = null;
    }

    function _removeStagedDelivery(deliveryId: string) {
        if (!deliveryId) return;
        _clearStandaloneRetry(deliveryId);
        delete _stagedTaskOutcomes[deliveryId];
        var idx = _stagedTaskOutcomeOrder.indexOf(deliveryId);
        if (idx >= 0) _stagedTaskOutcomeOrder.splice(idx, 1);
    }

    function _withdrawPendingHostMessageOutcome(deliveryId: string) {
        if (!deliveryId || _pendingHostMessages.length === 0) return;
        var standaloneId = 'task-outcome-' + deliveryId;
        for (var i = _pendingHostMessages.length - 1; i >= 0; i--) {
            var pendingMsg = _pendingHostMessages[i];
            if (!pendingMsg || typeof pendingMsg !== 'object') continue;
            var isStandaloneTarget = pendingMsg.id === standaloneId;
            var outcomes = Array.isArray(pendingMsg._nekoCommittedOutcomes)
                ? pendingMsg._nekoCommittedOutcomes
                : null;
            const removedBlocks: TaskOutcome[] = [];
            const keptOutcomes: OutcomeReceipt[] = [];
            var hadOutcomeEntry = false;
            if (outcomes) {
                for (var oi = 0; oi < outcomes.length; oi++) {
                    var entry = outcomes[oi];
                    if (entry && entry.deliveryId === deliveryId) {
                        hadOutcomeEntry = true;
                        if (entry.block) removedBlocks.push(entry.block);
                    } else if (entry) {
                        keptOutcomes.push(entry);
                    }
                }
                if (hadOutcomeEntry) {
                    pendingMsg._nekoCommittedOutcomes = keptOutcomes.length > 0 ? keptOutcomes : null;
                }
            }
            if (!isStandaloneTarget && !hadOutcomeEntry) continue;
            if (Array.isArray(pendingMsg.blocks)) {
                if (isStandaloneTarget) {
                    pendingMsg.blocks = pendingMsg.blocks.filter(function (blk) {
                        return !(blk && blk.type === 'task_outcome');
                    });
                } else if (removedBlocks.length > 0) {
                    pendingMsg.blocks = pendingMsg.blocks.filter(function (blk) {
                        if (!blk || blk.type !== 'task_outcome') return true;
                        var matchesRemoved = removedBlocks.some(function (rb) {
                            return rb.commissionId === blk.commissionId && rb.status === blk.status;
                        });
                        if (!matchesRemoved) return true;
                        var stillOwnedByKept = keptOutcomes.some(function (ko) {
                            return ko.block
                                && ko.block.commissionId === blk.commissionId
                                && ko.block.status === blk.status;
                        });
                        return stillOwnedByKept;
                    });
                }
            }
            var hasRemainingBlocks = Array.isArray(pendingMsg.blocks) && pendingMsg.blocks.length > 0;
            var hasBodyText = typeof pendingMsg.text === 'string' && pendingMsg.text.trim().length > 0;
            if ((isStandaloneTarget || pendingMsg.role === 'system') && !hasRemainingBlocks && !hasBodyText) {
                _pendingHostMessages.splice(i, 1);
            }
        }
    }

    function _removePendingAttachDelivery(deliveryId: string) {
        if (!deliveryId) return;
        Object.keys(_pendingAttachByTurnId).forEach(function (turnKey) {
            var list = _pendingAttachByTurnId[turnKey];
            if (!Array.isArray(list)) return;
            var filtered = list.filter(function (entry) { return entry.deliveryId !== deliveryId; });
            if (filtered.length > 0) {
                _pendingAttachByTurnId[turnKey] = filtered;
            } else {
                delete _pendingAttachByTurnId[turnKey];
            }
        });
    }

    function _findMessageById(messageId: string | null): MessageTarget | null {
        if (!messageId) return null;
        var host = getHost();
        if (host && typeof host.getState === 'function') {
            var snapshot = host.getState();
            var msgs = snapshot && Array.isArray(snapshot.messages) ? snapshot.messages : [];
            for (var i = msgs.length - 1; i >= 0; i--) {
                if (msgs[i] && msgs[i].id === messageId) return { source: 'host', message: msgs[i] };
            }
        }
        for (var j = _pendingHostMessages.length - 1; j >= 0; j--) {
            if (_pendingHostMessages[j] && _pendingHostMessages[j].id === messageId) {
                return { source: 'pending', message: _pendingHostMessages[j] };
            }
        }
        return null;
    }

    function _extractMessageSeq(message: ChatMessage) {
        var id = message && typeof message.id === 'string' ? message.id : '';
        var match = id.match(/-(\d+)$/);
        return match ? Number(match[1]) : -1;
    }

    function _isPendingCandidateNewer(pendingMsg: QueuedMessage, hostMsg: ChatMessage) {
        if (!pendingMsg) return false;
        if (!hostMsg) return true;
        if (pendingMsg.id && hostMsg.id && pendingMsg.id === hostMsg.id) return false;
        var pCreated = typeof pendingMsg.createdAt === 'number' && Number.isFinite(pendingMsg.createdAt)
            ? pendingMsg.createdAt : null;
        var hCreated = typeof hostMsg.createdAt === 'number' && Number.isFinite(hostMsg.createdAt)
            ? hostMsg.createdAt : null;
        if (pCreated !== null && hCreated !== null && pCreated !== hCreated) {
            return pCreated > hCreated;
        }
        var pSeq = _extractMessageSeq(pendingMsg);
        var hSeq = _extractMessageSeq(hostMsg);
        if (pSeq >= 0 && hSeq >= 0 && pSeq !== hSeq) {
            return pSeq > hSeq;
        }
        return true;
    }

    function _findLatestAssistantMessageByTurnId(turnId: string): MessageTarget | null {
        if (!turnId) return null;
        let hostCandidate: MessageTarget | null = null;
        var host = getHost();
        if (host && typeof host.getState === 'function') {
            var snapshot = host.getState();
            var msgs = snapshot && Array.isArray(snapshot.messages) ? snapshot.messages : [];
            for (var i = msgs.length - 1; i >= 0; i--) {
                var m = msgs[i];
                if (m && m.role === 'assistant' && String(m.turnId || '') === turnId) {
                    hostCandidate = { source: 'host', message: m };
                    break;
                }
            }
        }
        let pendingCandidate: MessageTarget | null = null;
        for (var j = _pendingHostMessages.length - 1; j >= 0; j--) {
            var pm = _pendingHostMessages[j];
            if (pm && pm.role === 'assistant' && String(pm.turnId || '') === turnId) {
                pendingCandidate = { source: 'pending', message: pm };
                break;
            }
        }
        if (hostCandidate && pendingCandidate) {
            return _isPendingCandidateNewer(pendingCandidate.message, hostCandidate.message)
                ? pendingCandidate
                : hostCandidate;
        }
        return pendingCandidate || hostCandidate;
    }

    function _blocksContainOutcome(blocks: MessageBlock[], block: TaskOutcome) {
        if (!Array.isArray(blocks) || !block) return false;
        return blocks.some(function (existing) {
            return existing && existing.type === 'task_outcome'
                && existing.commissionId === block.commissionId
                && existing.status === block.status;
        });
    }

    function _updateHostMessageSafely(host: MaybeHost, messageId: string, patch: Partial<ChatMessage>, options?: MessageUpdateOptions) {
        if (!host || typeof host.updateMessage !== 'function') return false;
        try {
            var res = arguments.length >= 4
                ? host.updateMessage(messageId, patch, options)
                : host.updateMessage(messageId, patch);
            return res !== false && res !== null;
        } catch (error) {
            console.warn('[ChatAdapter] host.updateMessage failed', messageId, error);
            return false;
        }
    }

    function _appendOutcomeBlockToTarget(target: MessageTarget, block: TaskOutcome, deliveryId: string) {
        var existingBlocks = Array.isArray(target.message.blocks) ? target.message.blocks.slice() : [];
        if (!_blocksContainOutcome(existingBlocks, block)) {
            existingBlocks.push(block);
        }
        if (target.source === 'host') {
            var host = getHost();
            if (!_updateHostMessageSafely(host, target.message.id, { blocks: existingBlocks })) {
                return false;
            }
            _rememberCommittedDelivery(deliveryId);
            return true;
        }
        target.message.blocks = existingBlocks;
        _recordPendingMessageOutcomes(target.message, [{
            deliveryId: deliveryId,
            turnId: target.message.turnId || '',
            block: block
        }]);
        _rememberCommittedDelivery(deliveryId);
        _tryFlushPendingHostMessages();
        return true;
    }

    function _preparePendingTaskOutcomes(message: QueuedMessage): PreparedOutcomes | null {
        if (!message || message.role !== 'assistant' || !message.turnId) return null;
        var turnKey = String(message.turnId);
        var pending = _pendingAttachByTurnId[turnKey];
        if (!Array.isArray(pending) || pending.length === 0) return null;
        if (!Array.isArray(message.blocks)) message.blocks = [];
        const deliveryIds: string[] = [];
        const entries: OutcomeReceipt[] = [];
        for (var i = 0; i < pending.length; i++) {
            var entry = pending[i];
            if (!entry || !entry.block) continue;
            if (_committedDeliveryIds[entry.deliveryId]) {
                deliveryIds.push(entry.deliveryId);
                continue;
            }
            if (!_blocksContainOutcome(message.blocks, entry.block)) {
                message.blocks.push(entry.block);
            }
            deliveryIds.push(entry.deliveryId);
            entries.push({
                deliveryId: entry.deliveryId,
                turnId: turnKey,
                block: entry.block
            });
        }
        return deliveryIds.length > 0 ? { turnKey: turnKey, deliveryIds: deliveryIds, entries: entries } : null;
    }

    function _commitPreparedTaskOutcomes(prepared: PreparedOutcomes | null) {
        if (!prepared || !prepared.turnKey || !Array.isArray(prepared.deliveryIds) || prepared.deliveryIds.length === 0) {
            return;
        }
        const consumed: Record<string, boolean> = {};
        for (var i = 0; i < prepared.deliveryIds.length; i++) {
            var id = prepared.deliveryIds[i];
            if (!id) continue;
            consumed[id] = true;
            _rememberCommittedDelivery(id);
        }
        var list = _pendingAttachByTurnId[prepared.turnKey];
        if (Array.isArray(list)) {
            var remaining = list.filter(function (entry) { return !entry || !consumed[entry.deliveryId]; });
            if (remaining.length > 0) {
                _pendingAttachByTurnId[prepared.turnKey] = remaining;
            } else {
                delete _pendingAttachByTurnId[prepared.turnKey];
            }
        }
    }

    function _collectTaskOutcomeBlocksFromMessageIds(messageIds: string[]): TaskOutcome[] {
        const collected: TaskOutcome[] = [];
        if (!Array.isArray(messageIds) || messageIds.length === 0) return collected;
        for (var i = 0; i < messageIds.length; i++) {
            var id = messageIds[i];
            if (!id) continue;
            var found = _findMessageById(id);
            if (!found || !Array.isArray(found.message.blocks)) continue;
            for (var j = 0; j < found.message.blocks.length; j++) {
                var blk = found.message.blocks[j];
                if (blk && blk.type === 'task_outcome' && !_blocksContainOutcome(collected, blk)) {
                    collected.push(blk);
                }
            }
        }
        return collected;
    }

    function _prepareMergedTaskOutcomeBlocks(messageId: string | null, turnId: string | undefined, nextBlocks: MessageBlock[], extraOutcomes?: TaskOutcome[]) {
        var merged = Array.isArray(nextBlocks) ? nextBlocks.slice() : [];
        if (Array.isArray(extraOutcomes)) {
            for (var e = 0; e < extraOutcomes.length; e++) {
                var extraBlk = extraOutcomes[e];
                if (extraBlk && extraBlk.type === 'task_outcome' && !_blocksContainOutcome(merged, extraBlk)) {
                    merged.push(extraBlk);
                }
            }
        }
        var found = _findMessageById(messageId);
        if (found && Array.isArray(found.message.blocks)) {
            for (var i = 0; i < found.message.blocks.length; i++) {
                var blk = found.message.blocks[i];
                if (blk && blk.type === 'task_outcome' && !_blocksContainOutcome(merged, blk)) {
                    merged.push(blk);
                }
            }
        }
        var prepared = null;
        if (turnId && Array.isArray(_pendingAttachByTurnId[String(turnId)])) {
            var turnKey = String(turnId);
            var pending = _pendingAttachByTurnId[turnKey];
            const deliveryIds: string[] = [];
            for (var j = 0; j < pending.length; j++) {
                var entry = pending[j];
                if (entry && entry.block) {
                    if (!_committedDeliveryIds[entry.deliveryId] && !_blocksContainOutcome(merged, entry.block)) {
                        merged.push(entry.block);
                    }
                    deliveryIds.push(entry.deliveryId);
                }
            }
            if (deliveryIds.length > 0) {
                prepared = { turnKey: turnKey, deliveryIds: deliveryIds };
            }
        }
        return { blocks: merged, prepared: prepared };
    }

    function _queueStagedDeliveriesForTurn(deliveryIds: string[] | null, turnId: string) {
        if (!Array.isArray(deliveryIds) || !turnId) return;
        for (var i = 0; i < deliveryIds.length; i++) {
            var deliveryId = String(deliveryIds[i] || '').trim();
            if (!deliveryId || _committedDeliveryIds[deliveryId]) continue;
            var staged = _stagedTaskOutcomes[deliveryId];
            if (!staged || !staged.block) continue;
            var existingTarget = _findLatestAssistantMessageByTurnId(turnId);
            if (existingTarget) {
                if (_appendOutcomeBlockToTarget(existingTarget, staged.block, deliveryId)) {
                    _removeStagedDelivery(deliveryId);
                }
            } else {
                _pendingAttachByTurnId[turnId] = _pendingAttachByTurnId[turnId] || [];
                _pendingAttachByTurnId[turnId].push({ deliveryId: deliveryId, block: staged.block });
                _removeStagedDelivery(deliveryId);
            }
        }
    }

    function getAssistantTurnSpokenText() {
        var raw = typeof _state.spokenText === 'string' ? _state.spokenText : '';
        return raw.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim();
    }

    function _applySpokenStreamTextToMessageObject(messageOrPatch: Partial<ChatMessage>) {
        if (!messageOrPatch || !_state.spokenSplit) return;
        messageOrPatch.spokenStreamText = getAssistantTurnSpokenText();
    }

    // 同一口播分流段内若产生了多个气泡（realistic 模式），只有最新气泡承载该段累计口播文本，
    // 同段早期气泡置 spokenStreamText='' 静音（不漏出原始界面正文，也不与跨段同前缀文本混淆）。
    function _collectEarlierSegmentBubbleIds(activeMessageId: string) {
        if (!_state.spokenSplit) return [];
        var bubbles = _state.turnBubbles;
        if (!Array.isArray(bubbles) || bubbles.length === 0) return [];
        const ids: string[] = [];
        for (var i = 0; i < bubbles.length; i++) {
            var b = bubbles[i];
            var bid = b && b.dataset && b.dataset.reactChatMessageId ? b.dataset.reactChatMessageId : '';
            if (!bid || bid === activeMessageId) continue;
            if (ids.indexOf(bid) === -1) ids.push(bid);
        }
        return ids;
    }

    function _muteBubbleIdsSpokenText(bubbleIds: string[]) {
        if (!Array.isArray(bubbleIds) || bubbleIds.length === 0) return;
        var host = getHost();
        for (var i = 0; i < bubbleIds.length; i++) {
            var bid = bubbleIds[i];
            if (!bid) continue;
            var patched = false;
            if (host && typeof host.updateMessage === 'function') {
                patched = _updateHostMessageSafely(host, bid, { spokenStreamText: '' });
            }
            if (!patched) {
                _patchPendingHostMessage(bid, { spokenStreamText: '' });
            }
        }
    }

    function _attachDeferredMuteBubbleIds(message: QueuedMessage, activeMessageId: string) {
        if (!message || typeof message !== 'object') return;
        var ids = _collectEarlierSegmentBubbleIds(activeMessageId);
        if (ids.length === 0) return;
        var existing = Array.isArray(message._nekoDeferredMuteBubbleIds)
            ? message._nekoDeferredMuteBubbleIds.slice()
            : [];
        for (var i = 0; i < ids.length; i++) {
            if (existing.indexOf(ids[i]) === -1) existing.push(ids[i]);
        }
        try {
            Object.defineProperty(message, '_nekoDeferredMuteBubbleIds', {
                value: existing,
                writable: true,
                configurable: true,
                enumerable: false
            });
        } catch (_) {
            message._nekoDeferredMuteBubbleIds = existing;
        }
    }

    function _muteEarlierSegmentBubblesSpokenText(activeMessageId: string) {
        _muteBubbleIdsSpokenText(_collectEarlierSegmentBubbleIds(activeMessageId));
    }

    function _syncSpokenStreamTextToActiveBubble(spokenText: string, turnId: string) {
        if (!spokenText) return;
        var targetId = _state.activeBubble
            && _state.activeBubble.dataset
            && _state.activeBubble.dataset.reactChatMessageId
            ? _state.activeBubble.dataset.reactChatMessageId
            : '';
        if (!targetId && turnId && !_state.spokenAwaitingBubble) {
            var found = _findLatestAssistantMessageByTurnId(turnId);
            if (found && found.message) targetId = found.message.id;
        }
        if (!targetId) return;
        var host = getHost();
        var updatedInHost = false;
        if (host && typeof host.updateMessage === 'function') {
            try {
                updatedInHost = Boolean(host.updateMessage(targetId, { spokenStreamText: spokenText }));
            } catch (error) {
                console.warn('[ChatAdapter] host.updateMessage failed', targetId, error);
                updatedInHost = false;
            }
        }
        if (updatedInHost) {
            _muteEarlierSegmentBubblesSpokenText(targetId);
            return;
        }
        if (_patchPendingHostMessage(targetId, { spokenStreamText: spokenText })) {
            for (var p = _pendingHostMessages.length - 1; p >= 0; p--) {
                if (_pendingHostMessages[p] && _pendingHostMessages[p].id === targetId) {
                    _attachDeferredMuteBubbleIds(_pendingHostMessages[p], targetId);
                    break;
                }
            }
        }
    }

    function _storeStagedOutcome(deliveryId: string, block: TaskOutcome) {
        if (!_stagedTaskOutcomes[deliveryId]) {
            _stagedTaskOutcomeOrder.push(deliveryId);
            while (_stagedTaskOutcomeOrder.length > _STAGED_TASK_OUTCOME_MAX) {
                var oldest = _stagedTaskOutcomeOrder.shift();
                if (oldest) {
                    _clearStandaloneRetry(oldest);
                    delete _stagedTaskOutcomes[oldest];
                }
            }
        }
        _stagedTaskOutcomes[deliveryId] = {
            deliveryId: deliveryId,
            block: block,
            stagedAt: Date.now()
        };
    }

    function _scheduleStandaloneOutcomeRetry(deliveryId: string) {
        var count = _standaloneRetryCounts[deliveryId] || 0;
        if (count >= _STANDALONE_RETRY_MAX || _standaloneRetryTimers[deliveryId]) return;
        _standaloneRetryCounts[deliveryId] = count + 1;
        _standaloneRetryTimers[deliveryId] = setTimeout(function () {
            delete _standaloneRetryTimers[deliveryId];
            if (_committedDeliveryIds[deliveryId] || !_stagedTaskOutcomes[deliveryId]) return;
            commitReactTaskOutcome({ delivery_id: deliveryId, mode: 'standalone' });
        }, _STANDALONE_RETRY_DELAY_MS);
    }

    function stageReactTaskOutcome(frame: OutcomeFrame) {
        if (_isPetWindowInMultiWindowMode()) return false;
        if (!frame || typeof frame !== 'object') return false;
        var deliveryId = String(frame.delivery_id || frame.deliveryId || '').trim();
        var block = normalizeTaskOutcomeBlock(frame.block);
        if (!deliveryId || !block) return false;
        _storeStagedOutcome(deliveryId, block);
        return true;
    }

    function commitReactTaskOutcome(frame: OutcomeFrame) {
        if (_isPetWindowInMultiWindowMode()) return false;
        if (!frame || typeof frame !== 'object') return false;
        var deliveryId = String(frame.delivery_id || frame.deliveryId || '').trim();
        var mode = String(frame.mode || '').trim();
        if (!deliveryId) return false;

        // withdraw 仅用于清理过期冗余（同委托更新覆盖 / 切角色 / 清聊），绝不上屏
        if (mode === 'withdraw') {
            _removeStagedDelivery(deliveryId);
            _removePendingAttachDelivery(deliveryId);
            _withdrawPendingHostMessageOutcome(deliveryId);
            return true;
        }

        if (_committedDeliveryIds[deliveryId]) {
            _removeStagedDelivery(deliveryId);
            return true;
        }

        var staged = _stagedTaskOutcomes[deliveryId];
        var block = (staged && staged.block) || normalizeTaskOutcomeBlock(frame.block);
        if (!block) return false;

        var turnId = String(frame.turn_id || frame.turnId || '').trim();
        if (mode === 'attach' && turnId) {
            var target = _findLatestAssistantMessageByTurnId(turnId);
            if (target) {
                var attached = _appendOutcomeBlockToTarget(target, block, deliveryId);
                if (attached) {
                    _removeStagedDelivery(deliveryId);
                } else if (!staged) {
                    _storeStagedOutcome(deliveryId, block);
                }
                return attached;
            }
            _pendingAttachByTurnId[turnId] = _pendingAttachByTurnId[turnId] || [];
            var alreadyQueued = _pendingAttachByTurnId[turnId].some(function (entry) {
                return entry && entry.deliveryId === deliveryId;
            });
            if (!alreadyQueued) {
                _pendingAttachByTurnId[turnId].push({ deliveryId: deliveryId, block: block });
            }
            _removeStagedDelivery(deliveryId);
            return true;
        }

        // standalone（以及缺少 turn_id 的兜底）：直接独立上屏，写宿主成功后再清暂存并记账，失败保留暂存并有界重试
        var fallbackAuthor = (block.familiar && block.familiar.title)
            || (window.t ? window.t('agent.taskOutcome.familiarFallback', 'Familiar') : 'Familiar');
        const standaloneMessage: QueuedMessage = {
            id: 'task-outcome-' + deliveryId,
            role: 'system',
            author: String(fallbackAuthor || 'Familiar').trim() || 'Familiar',
            time: getCurrentTimeString(),
            createdAt: Date.now(),
            blocks: [block],
            status: 'sent'
        };
        var host = getHost();
        if (host && typeof host.appendMessage === 'function') {
            _bindPowerDetailBridgeToHost(host);
            _tryFlushPendingHostMessages();
            if (_pendingHostMessages.length > 0) {
                _recordPendingMessageOutcomes(standaloneMessage, [{
                    deliveryId: deliveryId,
                    turnId: '',
                    block: block
                }]);
                _queuePendingHostMessage(standaloneMessage);
                _removeStagedDelivery(deliveryId);
                _removePendingAttachDelivery(deliveryId);
                _rememberCommittedDelivery(deliveryId);
                return true;
            } else if (!appendHostMessageSafely(host, standaloneMessage, 'task_outcome_standalone')) {
                if (!staged) _storeStagedOutcome(deliveryId, block);
                _scheduleStandaloneOutcomeRetry(deliveryId);
                return false;
            }
            _removeStagedDelivery(deliveryId);
            _removePendingAttachDelivery(deliveryId);
            _rememberCommittedDelivery(deliveryId);
            return true;
        }
        _recordPendingMessageOutcomes(standaloneMessage, [{
            deliveryId: deliveryId,
            turnId: '',
            block: block
        }]);
        _queuePendingHostMessage(standaloneMessage);
        _removeStagedDelivery(deliveryId);
        _removePendingAttachDelivery(deliveryId);
        _rememberCommittedDelivery(deliveryId);
        _tryFlushPendingHostMessages();
        return true;
    }

    // 严禁走 openExternalUrl 甩进系统浏览器：所有使魔详文深链统一经由 AgentHUD.openPowerWindow(ref)
    // 返回 undefined 以满足 React Chat Zod hostCallback 的 z.void() 校验。
    function openReactPowerDetail(ref: PowerDetailRef) {
        var normalized = normalizePowerDetailRef(ref);
        if (!normalized) return undefined;
        if (window.AgentHUD && typeof window.AgentHUD.openPowerWindow === 'function') {
            try {
                window.AgentHUD.openPowerWindow(normalized);
            } catch (error) {
                console.warn('[ChatAdapter] AgentHUD.openPowerWindow failed', error);
            }
        }
        return undefined;
    }

    function _bindPowerDetailBridgeToHost(host: MaybeHost) {
        if (!host || typeof host.setViewProps !== 'function') return;
        if (_powerDetailBridgeBoundHost === host) return;
        _powerDetailBridgeBoundHost = host;
        try {
            host.setViewProps({ onOpenPowerDetail: openReactPowerDetail });
        } catch (error) {
            _powerDetailBridgeBoundHost = null;
            console.warn('[ChatAdapter] bind onOpenPowerDetail failed', error);
        }
    }

    // ======================== 串门台词（visit_line / visit_line_delta） ========================

    // 说话人 → 角色：对端（访客猫娘 / 对方亲人）一律 'tool'（OD-19，样式在 index.css）；
    // 本侧猫娘是她自己（assistant），本侧亲人是用户自己（user）
    function visitLineRole(speaker?: VisitLine['speaker']): Role {
        if (!speaker || speaker.self !== true) return 'tool';
        return speaker.kind === 'human' ? 'user' : 'assistant';
    }

    /**
     * visit-chat.js 拼好一行台词后交到这里上屏（新建或原地更新同一条气泡）。
     * spec: {messageId, speaker, author, avatarUrl, text, notice, replace}
     * 台词块一律纯文本（§3.6.6）：不走 SmartTextBlock / ReactMarkdown，对端塞的
     * Markdown 图片 / 链接原样显示、不加载、不可点。
     */
    function upsertReactUserStickerMessage(payload: StickerMessage) {
        var host = getHost();
        if (!host || !payload || !payload.messageId) return null;
        var rawItems = Array.isArray(payload.items) ? payload.items : [];
        const blocks: MessageBlock[] = [];
        for (var i = 0; i < rawItems.length; i += 1) {
            var item = rawItems[i];
            if (!item || typeof item.id !== 'string' || !item.id.trim()
                    || typeof item.url !== 'string' || !item.url.trim()) continue;
            blocks.push({
                type: 'sticker',
                stickerId: item.id.trim(),
                url: item.url.trim(),
                label: typeof item.label === 'string' ? item.label : '',
                description: typeof item.description === 'string' ? item.description : '',
                animated: !!item.animated
            });
        }
        if (blocks.length === 0) return null;
        var messageId = String(payload.messageId);
        var status = payload.status || 'sending';
        var messages = typeof host.getState === 'function' ? (host.getState().messages || []) : [];
        var exists = messages.some(function (message) { return message && message.id === messageId; });
        if (exists && typeof host.updateMessage === 'function') {
            host.updateMessage(messageId, { blocks: blocks, status: status });
            return messageId;
        }
        if (typeof host.appendMessage !== 'function') return null;
        var author = getRoleDisplayName('user', '');
        return host.appendMessage({
            id: messageId,
            role: 'user',
            author: author,
            time: getCurrentTimeString(),
            createdAt: Date.now(),
            avatarLabel: author ? String(author).trim().slice(0, 1).toUpperCase() : undefined,
            blocks: blocks,
            status: status
        });
    }

    function renderVisitLine(spec: VisitLine) {
        var host = getHost();
        if (!spec || !spec.messageId) return false;
        var role = visitLineRole(spec.speaker);
        var author = sanitizeDisplayName(spec.author) || (role === 'user' ? getCurrentUserName() : getCurrentAssistantName());
        var customBlocks = Array.isArray(spec.blocks) ? structuredBlocksFrom(spec.blocks) : [];
        const blocks: MessageBlock[] = customBlocks.length > 0
            ? customBlocks
            : [{ type: 'text', text: String(spec.text || ''), plain_text: true }];
        if (spec.notice) {
            blocks.push({ type: 'status', tone: 'info', text: String(spec.notice) });
        }
        var avatarUrl = role === 'assistant' ? getAssistantAvatarUrl() : (spec.avatarUrl || '');
        const patch: Omit<ChatMessage, 'id' | 'time' | 'createdAt'> = {
            role: role,
            author: author,
            avatarLabel: Array.from(author)[0] ? Array.from(author)[0].toUpperCase() : undefined,
            avatarUrl: avatarUrl || undefined,
            blocks: blocks,
            status: 'sent'
        };
        // 串门台词按 (lp, side_rank) 落位：visit-chat 算好的排序键（没有就照常追加到末尾）
        if (typeof spec.sortKey === 'number' && isFinite(spec.sortKey)) patch.sortKey = spec.sortKey;
        var messages = host && typeof host.getState === 'function' ? (host.getState().messages || []) : [];
        var exists = messages.some(function (message) { return message && message.id === spec.messageId; });
        if (exists && host && typeof host.updateMessage === 'function') {
            host.updateMessage(spec.messageId, patch);
            return true;
        }
        var message = Object.assign({
            id: spec.messageId,
            time: getCurrentTimeString(),
            createdAt: Date.now()
        }, patch);
        if (host && typeof host.appendMessage === 'function') {
            _tryFlushPendingHostMessages();
            return !!appendHostMessageSafely(host, message, 'visit_line');
        }
        var pending = _pendingHostMessages.find(function (m) { return m.id === spec.messageId; });
        if (pending) {
            Object.assign(pending, patch);
        } else {
            _queuePendingHostMessage(message);
        }
        _tryFlushPendingHostMessages();
        return true;
    }

    // ======================== refreshReactAssistantAvatars ========================

    function refreshReactAssistantAvatars() {
        const host = getHost();
        if (!host || typeof host.getState !== 'function' || typeof host.updateMessage !== 'function') return;
        var avatarUrl = getAssistantAvatarUrl();
        var snapshot = host.getState();
        if (!snapshot || !Array.isArray(snapshot.messages)) return;
        snapshot.messages.forEach(function (message) {
            if (!message || message.role !== 'assistant') return;
            host.updateMessage(message.id, {
                author: getCurrentAssistantName(),
                avatarLabel: getAssistantAvatarLabel(),
                avatarUrl: avatarUrl || undefined
            });
        });
    }

    // ======================== 导出 AssistantTurnPipeline 与全局兼容函数 ========================

    const pipeline: AssistantTurnPipeline = {
        getSnapshot: getSnapshot,
        isInFlight: isInFlight,
        subscribe: subscribe,
        whenDrained: whenDrained,
        getPendingDrainWaiterCount: getPendingDrainWaiterCount,
        getVersion: getVersion,
        getActiveBubble: getActiveBubble,
        getTurnBubbles: getTurnBubbles,
        getTurnAttachments: getTurnAttachments,
        hasPendingOutputBacklog: hasPendingOutputBacklog,
        hasActiveTurnState: hasActiveTurnState,
        setTurnId: setTurnId,
        clearPendingMusicCommand: clearPendingMusicCommand,
        clearActiveBubble: clearActiveBubble,
        setTurnBubbles: setTurnBubbles,
        clearSpokenState: clearSpokenState,
        flushAndSealTurnEnd: flushAndSealTurnEnd,
        flushAndSettleOnDisconnect: flushAndSettleOnDisconnect,
        markClosedGameSession: markClosedGameSession,
        stopOutputOnSessionEnd: stopOutputOnSessionEnd,
        discardCurrentTurn: discardCurrentTurn,
        resetForRecordingStop: resetForRecordingStop,
        captureSwitchSnapshot: captureSwitchSnapshot,
        restoreSwitchSnapshot: restoreSwitchSnapshot,
        beginTurn: beginTurn,
        ingestTextChunk: ingestTextChunk,
        ingestSpokenStreamText: ingestSpokenStreamText,
        sealTurnEnd: sealTurnEnd,
        flushNow: flushNow,
        reset: pipelineReset,
        appendMessage: appendMessage,
        createAssistantBubble: createAssistantBubble,
        processRealisticQueue: processRealisticQueue,
        setMessageStatus: setReactMessageStatus,
        appendUserMessage: appendReactUserMessage,
        upsertUserStickerMessage: upsertReactUserStickerMessage,
        appendChatBlocks: appendReactChatBlocks,
        appendHtmlCard: appendReactHtmlCard,
        appendTopicHint: appendReactTopicHint,
        removeTopicHint: removeReactTopicHint,
        stageTaskOutcome: stageReactTaskOutcome,
        commitTaskOutcome: commitReactTaskOutcome,
        openPowerDetail: openReactPowerDetail,
        renderVisitLine: renderVisitLine,
        getSpokenText: getAssistantTurnSpokenText,
        getLegacyGlobalWriteCounts: function () {
            return Object.assign({}, _legacyGlobalWriteCounts);
        }
    };

    window.AssistantTurnPipeline = pipeline;

    window.appendMessage = appendMessage;
    window.createAssistantBubble = createAssistantBubble;
    var _bubbleAlias = _desktopShellLegacyAlias('createGeminiBubble', 'createAssistantBubble');
    if (_bubbleAlias) Object.defineProperty(window, 'createGeminiBubble', _bubbleAlias);
    window.processRealisticQueue = processRealisticQueue;
    window.setReactMessageStatus = setReactMessageStatus;
    window.getCurrentTimeString = getCurrentTimeString;
    window.checkAndUnlockFirstDialogueAchievement = checkAndUnlockFirstDialogueAchievement;
    window._tryFlushPendingHostMessages = _tryFlushPendingHostMessages;
    window._clearPendingHostMessagesByIds = _clearPendingHostMessagesByIds;
    window._resetReactChatSwitchState = _resetReactChatSwitchState;
    window.appendReactTopicHint = appendReactTopicHint;
    window.appendReactChatBlocks = appendReactChatBlocks;
    window.removeReactTopicHint = removeReactTopicHint;
    window.stageReactTaskOutcome = stageReactTaskOutcome;
    window.commitReactTaskOutcome = commitReactTaskOutcome;
    window.handleReactTaskOutcomeStage = stageReactTaskOutcome;
    window.handleReactTaskOutcomeCommit = commitReactTaskOutcome;
    window.openReactPowerDetail = openReactPowerDetail;
    window.getAssistantTurnSpokenText = getAssistantTurnSpokenText;

    // 统一收口 window.appChat（原 app-chat.js 物理删除后由本模块无条件初始化/合并）
    window.appChat = Object.assign(window.appChat || {}, {
        getCurrentTimeString: getCurrentTimeString,
        ensureUserDisplayName: ensureUserDisplayName,
        checkAndUnlockFirstDialogueAchievement: checkAndUnlockFirstDialogueAchievement,
        markAssistantVisibleResponse: markAssistantVisibleResponse,
        markFirstUserInput: markFirstUserInput,
        isFirstUserInput: isFirstUserInput,
        isFirstAIResponse: isFirstAIResponse,
        appendMessage: appendMessage,
        createAssistantBubble: createAssistantBubble,
        processRealisticQueue: processRealisticQueue,
        appendReactUserMessage: appendReactUserMessage,
        upsertReactUserStickerMessage: upsertReactUserStickerMessage,
        appendReactChatBlocks: appendReactChatBlocks,
        appendReactTopicHint: appendReactTopicHint,
        removeReactTopicHint: removeReactTopicHint,
        stageReactTaskOutcome: stageReactTaskOutcome,
        commitReactTaskOutcome: commitReactTaskOutcome,
        handleTaskOutcomeStage: stageReactTaskOutcome,
        handleTaskOutcomeCommit: commitReactTaskOutcome,
        openPowerDetail: openReactPowerDetail,
        getAssistantTurnSpokenText: getAssistantTurnSpokenText,
        setReactMessageStatus: setReactMessageStatus,
        renderVisitLine: renderVisitLine
    } satisfies AppChat);

    // 头像更新事件
    window.addEventListener('chat-avatar-display-updated', refreshReactAssistantAvatars);
    window.addEventListener('chat-avatar-preview-updated', refreshReactAssistantAvatars);
    window.addEventListener('chat-avatar-preview-cleared', refreshReactAssistantAvatars);
    window.addEventListener('neko:tutorial-chat-identity-changed', refreshReactAssistantAvatars);
    window.addEventListener('neko-character-switch-settled', function () {
        _suspendedSwitchSnapshot = null;
    });
    window.addEventListener('neko-assistant-turn-start', function (event) {
        const detail = (event as CustomEvent<TurnStartDetail>).detail;
        var nextTurnId = detail && detail.turnId ? String(detail.turnId).trim() : '';
        var meta = detail && detail.meta && typeof detail.meta === 'object' ? detail.meta : null;
        var mirror = meta && meta.mirror && typeof meta.mirror === 'object' ? meta.mirror : null;
        var gameRoute = meta && meta.game_route && typeof meta.game_route === 'object' ? meta.game_route : null;
        var metaSource = meta && meta.source ? String(meta.source).trim() : '';
        var isGameMirror = metaSource === 'game_route'
            || metaSource === 'game_llm'
            || metaSource === 'game-llm-result'
            || Boolean(gameRoute && gameRoute.session_id);
        var rawMirroredSessionId = (mirror && mirror.session_id)
            || (gameRoute && gameRoute.session_id)
            || '';
        var mirroredSessionId = (isGameMirror && rawMirroredSessionId)
            ? String(rawMirroredSessionId).trim()
            : '';
        var isClosedMirroredSession = Boolean(
            mirroredSessionId && _closedGameSessionIds[mirroredSessionId] === true
        );
        if (nextTurnId) {
            if (isClosedMirroredSession) {
                // Late frame for an already-closed minigame session arriving via the WS
                // entry must stay revoked instead of clearing revocation and writing back.
                _revokedGameCaptionTurnIds[nextTurnId] = true;
            } else {
                delete _revokedGameCaptionTurnIds[nextTurnId];
            }
            var revokedTurnKeys = Object.keys(_revokedGameCaptionTurnIds);
            if (revokedTurnKeys.length > 32) {
                for (var rk = 0; rk < revokedTurnKeys.length - 16; rk += 1) {
                    var oldRevokedKey = revokedTurnKeys[rk];
                    if (oldRevokedKey !== nextTurnId) {
                        delete _revokedGameCaptionTurnIds[oldRevokedKey];
                    }
                }
            }
        }
        _activeTurnGameSessionTurnId = (mirroredSessionId && !isClosedMirroredSession) ? nextTurnId : '';
        _activeTurnGameSessionId = (mirroredSessionId && !isClosedMirroredSession) ? mirroredSessionId : '';
    });
    function markClosedGameSession(sessionId: string) {
        var sid = sessionId ? String(sessionId).trim() : '';
        if (!sid) return;
        _closedGameSessionIds[sid] = true;
        if (_activeOpenGameSessionId === sid) {
            _activeOpenGameSessionId = '';
        }
        if (_activeTurnGameSessionId === sid) {
            if (_activeTurnGameSessionTurnId) {
                _revokedGameCaptionTurnIds[_activeTurnGameSessionTurnId] = true;
                if (_state.captionSegmentsTurnId === _activeTurnGameSessionTurnId) {
                    _state.captionSegments = [];
                    _state.captionSegmentsTurnId = '';
                }
            }
            _activeTurnGameSessionId = '';
            _activeTurnGameSessionTurnId = '';
        }
    }

    window.addEventListener('neko-game-window-state-change', function (event) {
        const detail = (event as CustomEvent<GameWindowDetail>).detail;
        var sessionId = detail && detail.sessionId ? String(detail.sessionId).trim() : '';
        var gameType = detail && detail.gameType ? String(detail.gameType).trim() : '';
        if (detail && detail.action === 'opened') {
            if (sessionId && gameType) {
                _activeOpenGameSessionId = sessionId;
                delete _closedGameSessionIds[sessionId];
            }
            return;
        }
        if (!detail || detail.action !== 'closed') return;
        var trackedSessionId = _activeTurnGameSessionId || _activeOpenGameSessionId || '';
        var resolvedSessionId = (sessionId && gameType)
            ? sessionId
            : (!sessionId && !gameType ? trackedSessionId : '');
        if (resolvedSessionId) {
            markClosedGameSession(resolvedSessionId);
        } else if (!sessionId && !gameType) {
            _gameCaptionRevocationEpoch += 1;
            if (_activeTurnGameSessionTurnId) {
                _revokedGameCaptionTurnIds[_activeTurnGameSessionTurnId] = true;
                if (_state.captionSegmentsTurnId === _activeTurnGameSessionTurnId) {
                    _state.captionSegments = [];
                    _state.captionSegmentsTurnId = '';
                }
            }
        }
    });
    // init() 的 chat-avatar-preview-updated 事件可能在本脚本或 reactChatWindowHost 就绪前触发，
    // 延迟到所有同步脚本加载完成后主动刷新一次
    setTimeout(refreshReactAssistantAvatars, 0);
    // 同时尝试重放 host 未就绪期间缓存的消息并绑定使魔详文深链回调
    setTimeout(function () {
        var host = getHost();
        if (host) _bindPowerDetailBridgeToHost(host);
        _tryFlushPendingHostMessages();
    }, 0);

    // ======================== 标记 React chat adapter 已激活 ========================

    function hideOldChat() {
        if (document.body) {
            document.body.classList.add('react-chat-adapter-active');
        }
    }

    // 立即执行 + DOMContentLoaded + load 三重兜底
    if (document.body) {
        hideOldChat();
    }
    document.addEventListener('DOMContentLoaded', hideOldChat);
    window.addEventListener('load', hideOldChat);

    // ======================== 自动开启 React chat ========================

    async function waitForStartupBarrier() {
        if (typeof window.waitForStorageLocationStartupBarrier === 'function') {
            try {
                await window.waitForStorageLocationStartupBarrier();
            } catch (_) {}
        } else if (window.__nekoStorageLocationStartupBarrier
            && typeof window.__nekoStorageLocationStartupBarrier.then === 'function') {
            try {
                await window.__nekoStorageLocationStartupBarrier;
            } catch (_) {}
        }
    }

    async function autoOpenReactChat() {
        await waitForStartupBarrier();
        hideOldChat();
        if (window.__NEKO_MULTI_WINDOW__ && !/^\/chat(?:_full)?(?:\/|$)/.test(window.location.pathname || '')) {
            return;
        }
        var host = getHost();
        if (host && typeof host.openWindow === 'function') {
            _bindPowerDetailBridgeToHost(host);
            host.openWindow({ auto: true, source: 'auto' });
        } else {
            setTimeout(autoOpenReactChat, 200);
        }
    }

    if (document.readyState === 'complete') {
        setTimeout(autoOpenReactChat, 100);
    } else {
        window.addEventListener('load', function () {
            setTimeout(autoOpenReactChat, 100);
        });
    }

    console.log('[ChatAdapter] React-first chat adapter loaded. Old DOM chat bypassed.');
}
