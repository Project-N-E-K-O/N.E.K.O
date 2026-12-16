/**
 * app-interpage/cross-window-broadcast-and-bridge.js
 * Inter-page / cross-tab communication.
 *
 * Handles BroadcastChannel dispatch, postMessage listeners, model hot-reload, UI commands, and overlay cleanup.
 * Dependencies loaded before these parts:
 * - app-state.js -> window.appState, window.appConst
 * Runtime dependencies available by the time handlers fire:
 * - window.showStatusToast
 * - window.stopMicCapture / window.clearAudioQueue
 * - window.live2dManager / window.vrmManager
 * - initLive2DModel / initVRMModel globals
 * Load all parts in filename order; this is a classic global script (no import/export).
 */
(function () {
    'use strict';

    window.appInterpage = window.appInterpage || {};
    const I = window.__appInterpageParts || (window.__appInterpageParts = {});
    I.nekoBroadcastChannel = null;
    I._isRelayingYuiGuideHandoffSent = false;
    var _pendingYuiGuideChatMessages = [];
    var _yuiGuideChatFlushTimer = null;
    var _yuiGuideChatFlushAttempts = 0;
    var YUI_GUIDE_CHAT_FLUSH_MAX_ATTEMPTS = 50;
    var IDLE_CHAT_COMPACT_SURFACE_HEARTBEAT_MS = 1000;
    var idleChatCompactSurfaceHeartbeatTimer = 0;
    var idleChatCompactSurfaceLastPayload = null;
    var idleChatCompactSurfaceStateRetryTimer = 0;
    var idleChatCompactSurfaceStateRetryPayload = null;
    var idleChatCompactSurfaceStateRetryGeneration = 0;
    var idleChatCompactSurfaceTerminalWatermark = null;

    I.nextIdleChatLifecycleSequence = function nextIdleChatLifecycleSequence() {
        var sequence = Number(window.__nekoIdleChatLifecycleSequence);
        if (!Number.isSafeInteger(sequence) || sequence < 0 || sequence >= Number.MAX_SAFE_INTEGER) {
            sequence = 0;
        }
        sequence += 1;
        window.__nekoIdleChatLifecycleSequence = sequence;
        return sequence;
    };

    function watchAsyncPublishAck(result, onAsyncFailure) {
        if (
            typeof onAsyncFailure !== 'function'
            || !result
            || typeof result !== 'object'
            || !result.ack
            || typeof result.ack.then !== 'function'
        ) {
            return;
        }
        result.ack.then(function (ackResult) {
            if (!ackResult || ackResult.ok !== true) {
                try {
                    onAsyncFailure(ackResult || { ok: false, reason: 'ipc-publish-failed' });
                } catch (_) {}
            }
        }, function () {
            try {
                onAsyncFailure({ ok: false, reason: 'ipc-publish-failed' });
            } catch (_) {}
        });
    }

    I.postInterpageMessage = function postInterpageMessage(message, options) {
        if (!message || typeof message !== 'object') {
            return false;
        }
        var normalizedOptions = options || {};
        if (I.nekoBroadcastChannel && typeof I.nekoBroadcastChannel.postMessage === 'function') {
            try {
                var channelResult = normalizedOptions.targetScope
                    ? I.nekoBroadcastChannel.postMessage(message, normalizedOptions)
                    : I.nekoBroadcastChannel.postMessage(message);
                if (
                    channelResult
                    && typeof channelResult === 'object'
                    && Object.prototype.hasOwnProperty.call(channelResult, 'ok')
                ) {
                    if (channelResult.ok === true) {
                        watchAsyncPublishAck(channelResult, normalizedOptions.onAsyncFailure);
                        return true;
                    }
                    if (
                        channelResult.reason
                        && channelResult.reason !== 'transport-unavailable'
                        && channelResult.reason !== 'bus-destroyed'
                    ) {
                        return false;
                    }
                } else {
                    return true;
                }
            } catch (_) {
                // Fall through to CrossWindowBus / opener fallback when channel is temporarily unavailable.
            }
        }
        var bus = typeof I.getCrossWindowBus === 'function' ? I.getCrossWindowBus() : null;
        if (bus && typeof bus.publish === 'function') {
            var busResult = bus.publish(I.INTERPAGE_BUS_TOPIC || 'interpage', message, {
                targetScope: normalizedOptions.targetScope || 'others'
            });
            if (busResult && busResult.ok === true) {
                watchAsyncPublishAck(busResult, normalizedOptions.onAsyncFailure);
                return true;
            }
            if (
                busResult
                && busResult.reason
                && busResult.reason !== 'transport-unavailable'
                && busResult.reason !== 'bus-destroyed'
            ) {
                return false;
            }
        }
        if (
            normalizedOptions.openerFallback === true
            && window.opener
            && !window.opener.closed
            && typeof window.opener.postMessage === 'function'
        ) {
            try {
                window.opener.postMessage(message, window.location.origin);
                return true;
            } catch (_) {
                return false;
            }
        }
        return false;
    }

    I.stopIdleChatCompactSurfaceHeartbeat = function stopIdleChatCompactSurfaceHeartbeat() {
        if (!idleChatCompactSurfaceHeartbeatTimer) return;
        I.yuiGuideInterpageResources.clearInterval(idleChatCompactSurfaceHeartbeatTimer);
        idleChatCompactSurfaceHeartbeatTimer = 0;
    }

    I.stopIdleChatCompactSurfaceStateRetry = function stopIdleChatCompactSurfaceStateRetry() {
        idleChatCompactSurfaceStateRetryGeneration += 1;
        if (idleChatCompactSurfaceStateRetryTimer) {
            I.yuiGuideInterpageResources.clearTimeout(idleChatCompactSurfaceStateRetryTimer);
        }
        idleChatCompactSurfaceStateRetryTimer = 0;
        idleChatCompactSurfaceStateRetryPayload = null;
    }

    function isIdleChatCompactSurfaceLifecycleNewer(candidate, current) {
        var candidateTimestamp = Number(candidate && candidate.timestamp);
        var currentTimestamp = Number(current && current.timestamp);
        if (!Number.isFinite(candidateTimestamp) || candidateTimestamp <= 0 ||
            !Number.isFinite(currentTimestamp) || currentTimestamp <= 0) {
            return false;
        }
        if (candidateTimestamp !== currentTimestamp) return candidateTimestamp > currentTimestamp;
        var candidateSequence = Number(candidate && candidate.lifecycleSequence);
        var currentSequence = Number(current && current.lifecycleSequence);
        return Number.isSafeInteger(candidateSequence) && candidateSequence > 0 &&
            Number.isSafeInteger(currentSequence) && currentSequence > 0 &&
            candidateSequence > currentSequence;
    }

    I.canResumeIdleChatCompactSurfaceLifecycle = function canResumeIdleChatCompactSurfaceLifecycle(payload) {
        return !idleChatCompactSurfaceTerminalWatermark ||
            isIdleChatCompactSurfaceLifecycleNewer(payload, idleChatCompactSurfaceTerminalWatermark);
    };

    I.resumeIdleChatCompactSurfaceLifecycle = function resumeIdleChatCompactSurfaceLifecycle(payload) {
        if (!I.canResumeIdleChatCompactSurfaceLifecycle(payload)) return false;
        var wasUnavailable = !!idleChatCompactSurfaceTerminalWatermark;
        idleChatCompactSurfaceTerminalWatermark = null;
        I.stopIdleChatCompactSurfaceStateRetry();
        if (wasUnavailable && idleChatCompactSurfaceLastPayload &&
            idleChatCompactSurfaceLastPayload.available === false) {
            idleChatCompactSurfaceLastPayload = null;
        }
        return wasUnavailable;
    }

    function handleIdleChatCompactSurfaceAsyncPublishFailure(payload) {
        if (!payload || typeof payload !== 'object') return;
        if (payload.available === false) {
            if (idleChatCompactSurfaceTerminalWatermark === payload) {
                scheduleIdleChatCompactSurfaceStateRetry(payload);
            }
            return;
        }
        if (
            idleChatCompactSurfaceLastPayload === payload
            && I.canResumeIdleChatCompactSurfaceLifecycle(payload)
        ) {
            scheduleIdleChatCompactSurfaceStateRetry(payload);
        }
    }

    function tryPostIdleChatCompactSurfaceStateRetry() {
        var pendingPayload = idleChatCompactSurfaceStateRetryPayload;
        if (!pendingPayload) return true;
        if (pendingPayload.available !== false &&
            !I.canResumeIdleChatCompactSurfaceLifecycle(pendingPayload)) {
            I.stopIdleChatCompactSurfaceStateRetry();
            return true;
        }
        if (!I.postInterpageMessage(pendingPayload, {
            onAsyncFailure: function () {
                handleIdleChatCompactSurfaceAsyncPublishFailure(pendingPayload);
            }
        })) return false;
        if (pendingPayload.available !== false) {
            I.resumeIdleChatCompactSurfaceLifecycle(pendingPayload);
        } else {
            I.stopIdleChatCompactSurfaceStateRetry();
        }
        syncIdleChatCompactSurfaceHeartbeat(pendingPayload);
        return true;
    }

    function scheduleIdleChatCompactSurfaceStateRetry(payload) {
        idleChatCompactSurfaceStateRetryPayload = payload || null;
        if (!idleChatCompactSurfaceStateRetryPayload || idleChatCompactSurfaceStateRetryTimer) return;
        var generation = ++idleChatCompactSurfaceStateRetryGeneration;
        idleChatCompactSurfaceStateRetryTimer = I.yuiGuideInterpageResources.setTimeout(function () {
            if (generation !== idleChatCompactSurfaceStateRetryGeneration) return;
            idleChatCompactSurfaceStateRetryTimer = 0;
            var pendingPayload = idleChatCompactSurfaceStateRetryPayload;
            if (!pendingPayload) return;
            if (pendingPayload.available !== false && !I.isIdleChatSurfaceAvailable()) {
                I.postIdleChatCompactSurfaceUnavailable('retry-window-hidden');
                return;
            }
            if (!tryPostIdleChatCompactSurfaceStateRetry()) {
                scheduleIdleChatCompactSurfaceStateRetry(pendingPayload);
            }
        }, IDLE_CHAT_COMPACT_SURFACE_HEARTBEAT_MS);
    }

    I.isIdleChatSurfaceAvailable = function isIdleChatSurfaceAvailable() {
        var bridge = window.nekoChatWindow;
        if (bridge && typeof bridge.isIdleTargetAvailable === 'function') {
            try {
                return bridge.isIdleTargetAvailable() === true;
            } catch (_) {
                return false;
            }
        }
        return !document.hidden;
    };

    function startIdleChatCompactSurfaceHeartbeat() {
        if (idleChatCompactSurfaceHeartbeatTimer) return;
        idleChatCompactSurfaceHeartbeatTimer = I.yuiGuideInterpageResources.setInterval(function () {
            if (idleChatCompactSurfaceStateRetryPayload) {
                var pendingPayload = idleChatCompactSurfaceStateRetryPayload;
                if (pendingPayload.available !== false && !I.isIdleChatSurfaceAvailable()) {
                    I.postIdleChatCompactSurfaceUnavailable('heartbeat-window-hidden');
                    return;
                }
                if (!tryPostIdleChatCompactSurfaceStateRetry()) {
                    scheduleIdleChatCompactSurfaceStateRetry(pendingPayload);
                }
                return;
            }
            if (!I.isIdleChatSurfaceAvailable()) {
                I.postIdleChatCompactSurfaceUnavailable('heartbeat-window-hidden');
                return;
            }
            if (!I.nekoBroadcastChannel ||
                !idleChatCompactSurfaceLastPayload ||
                idleChatCompactSurfaceLastPayload.available === false ||
                !idleChatCompactSurfaceLastPayload.visible ||
                !idleChatCompactSurfaceLastPayload.screenRect) {
                I.stopIdleChatCompactSurfaceHeartbeat();
                return;
            }
            I.postInterpageMessage(Object.assign({}, idleChatCompactSurfaceLastPayload, {
                lanlan_name: I.getCurrentLanlanName(),
                timestamp: Date.now(),
                heartbeat: true
            }));
        }, IDLE_CHAT_COMPACT_SURFACE_HEARTBEAT_MS);
    }

    function syncIdleChatCompactSurfaceHeartbeat(payload) {
        idleChatCompactSurfaceLastPayload = payload || null;
        if (payload && payload.available !== false && payload.visible && payload.screenRect) {
            startIdleChatCompactSurfaceHeartbeat();
            return;
        }
        I.stopIdleChatCompactSurfaceHeartbeat();
    }

    function normalizeIdleChatCompactSurfaceScreenRect(detail) {
        if (!detail || typeof detail !== 'object') return null;
        var rect = Object.prototype.hasOwnProperty.call(detail, 'screenRect')
            ? detail.screenRect
            : detail;
        if (!rect || typeof rect !== 'object') return null;
        var left = Number(rect.left);
        var top = Number(rect.top);
        var width = Number(rect.width);
        var height = Number(rect.height);
        if (!Number.isFinite(left) || !Number.isFinite(top) ||
            !Number.isFinite(width) || !Number.isFinite(height) ||
            width <= 0 || height <= 0) {
            return null;
        }
        return { left: left, top: top, width: width, height: height };
    }

    I.postIdleChatCompactSurfaceState = function postIdleChatCompactSurfaceState(detail) {
        var available = !!(
            (!detail || detail.available !== false)
            && I.isIdleChatSurfaceAvailable()
        );
        var screenRect = available ? normalizeIdleChatCompactSurfaceScreenRect(detail) : null;
        var payload = {
            action: 'idle_chat_compact_surface_state',
            source: 'chat-window',
            lanlan_name: I.getCurrentLanlanName(),
            reason: detail && typeof detail.reason === 'string' ? detail.reason : '',
            available: available,
            visible: !!screenRect,
            screenRect: screenRect,
            resizeActive: !!(detail && detail.resizeActive),
            dragging: !!(detail && detail.dragging),
            timestamp: Date.now(),
            lifecycleSequence: I.nextIdleChatLifecycleSequence()
        };
        if (payload.available === false) {
            idleChatCompactSurfaceTerminalWatermark = payload;
        }
        if (payload.available !== false &&
            !I.canResumeIdleChatCompactSurfaceLifecycle(payload)) {
            return false;
        }
        var posted = I.postInterpageMessage(payload, {
            onAsyncFailure: function () {
                handleIdleChatCompactSurfaceAsyncPublishFailure(payload);
            }
        });
        // Keep the original lifecycle timestamp and retry independently. This
        // also covers available:true states without a positive geometry heartbeat.
        if (!posted) {
            scheduleIdleChatCompactSurfaceStateRetry(payload);
            return false;
        }
        if (payload.available !== false) {
            I.resumeIdleChatCompactSurfaceLifecycle(payload);
        } else {
            I.stopIdleChatCompactSurfaceStateRetry();
        }
        syncIdleChatCompactSurfaceHeartbeat(payload);
        return posted;
    };

    I.postIdleChatCompactSurfaceUnavailable = function postIdleChatCompactSurfaceUnavailable(reason) {
        var supersededRecovery = false;
        if (idleChatCompactSurfaceStateRetryPayload) {
            if (idleChatCompactSurfaceStateRetryPayload.available === false) {
                var pendingPayload = idleChatCompactSurfaceStateRetryPayload;
                var postedPending = tryPostIdleChatCompactSurfaceStateRetry();
                if (!postedPending) scheduleIdleChatCompactSurfaceStateRetry(pendingPayload);
                return postedPending;
            }
            // A newer unavailable state supersedes an undelivered recovery.
            I.stopIdleChatCompactSurfaceStateRetry();
            supersededRecovery = true;
        }
        if (!supersededRecovery && idleChatCompactSurfaceLastPayload &&
            idleChatCompactSurfaceLastPayload.available === false &&
            !idleChatCompactSurfaceHeartbeatTimer &&
            !idleChatCompactSurfaceStateRetryTimer) {
            return;
        }
        return I.postIdleChatCompactSurfaceState({
            available: false,
            screenRect: null,
            reason: reason || 'window-hidden'
        });
    };

    function scheduleYuiGuideChatMessageFlush(delay) {
        if (_yuiGuideChatFlushTimer) return;
        _yuiGuideChatFlushTimer = I.yuiGuideInterpageResources.setTimeout(
            flushPendingYuiGuideChatMessages,
            typeof delay === 'number' ? delay : 0
        );
    }

    I.clearYuiGuideChatFlushTimer = function clearYuiGuideChatFlushTimer() {
        if (!_yuiGuideChatFlushTimer) return;
        I.yuiGuideInterpageResources.clearTimeout(_yuiGuideChatFlushTimer);
        _yuiGuideChatFlushTimer = null;
    }

    var _pendingYuiGuideChatMessageIds = new Set();
    var _appliedYuiGuideChatMessageIds = new Set();
    var YUI_GUIDE_APPLIED_IDS_MAX = 256;

    function getYuiGuideMessageId(message) {
        return message && message.id !== undefined && message.id !== null ? String(message.id) : '';
    }

    function flushPendingYuiGuideChatMessages() {
        _yuiGuideChatFlushTimer = null;
        if (!_pendingYuiGuideChatMessages.length) {
            _yuiGuideChatFlushAttempts = 0;
            return;
        }

        var host = window.reactChatWindowHost;
        if (!host || typeof host.appendMessage !== 'function') {
            if (_yuiGuideChatFlushAttempts < YUI_GUIDE_CHAT_FLUSH_MAX_ATTEMPTS) {
                _yuiGuideChatFlushAttempts += 1;
                scheduleYuiGuideChatMessageFlush(100);
            } else {
                console.warn('[YuiGuide] Chat host was not ready; dropped guide chat messages:', _pendingYuiGuideChatMessages.length);
                _pendingYuiGuideChatMessages = [];
                _pendingYuiGuideChatMessageIds.clear();
                _yuiGuideChatFlushAttempts = 0;
            }
            return;
        }

        _yuiGuideChatFlushAttempts = 0;
        var batch = _pendingYuiGuideChatMessages.splice(0);
        batch.forEach(function (message) {
            var msgId = getYuiGuideMessageId(message);
            if (msgId) {
                _pendingYuiGuideChatMessageIds.delete(msgId);
            }
            try {
                var appendResult = host.appendMessage(message);
                if (msgId && appendResult !== null && appendResult !== false) {
                    _appliedYuiGuideChatMessageIds.add(msgId);
                    if (_appliedYuiGuideChatMessageIds.size > YUI_GUIDE_APPLIED_IDS_MAX) {
                        _appliedYuiGuideChatMessageIds.delete(_appliedYuiGuideChatMessageIds.values().next().value);
                    }
                }
            } catch (error) {
                console.warn('[YuiGuide] Failed to append guide chat message:', error);
            }
        });

        if (typeof host.openWindow === 'function') {
            try {
                host.openWindow();
            } catch (error) {
                console.warn('[YuiGuide] Failed to open guide chat window:', error);
            }
        }
    }

    I.appendYuiGuideChatMessage = function appendYuiGuideChatMessage(message) {
        if (!I.isStandaloneChatPage()) return;
        if (!message || typeof message !== 'object') return;
        var msgId = getYuiGuideMessageId(message);
        if (msgId) {
            if (_appliedYuiGuideChatMessageIds.has(msgId) || _pendingYuiGuideChatMessageIds.has(msgId)) return;
            _pendingYuiGuideChatMessageIds.add(msgId);
        }
        _pendingYuiGuideChatMessages.push(message);
        scheduleYuiGuideChatMessageFlush(0);
    }

    function updatePendingYuiGuideChatMessage(messageId, patch) {
        var targetId = String(messageId || '');
        if (!targetId || !patch || typeof patch !== 'object') {
            return false;
        }

        var updated = false;
        _pendingYuiGuideChatMessages = _pendingYuiGuideChatMessages.map(function (message) {
            if (!message || String(message.id) !== targetId) {
                return message;
            }
            updated = true;
            return Object.assign({}, message, patch);
        });
        return updated;
    }

    I.updateYuiGuideChatMessage = function updateYuiGuideChatMessage(messageId, patch) {
        if (!I.isStandaloneChatPage()) return;
        if (!messageId || !patch || typeof patch !== 'object') return;

        var host = window.reactChatWindowHost;
        if (host && typeof host.updateMessage === 'function') {
            try {
                var handled = host.updateMessage(messageId, patch);
                if (handled) {
                    return;
                }
            } catch (error) {
                console.warn('[YuiGuide] Failed to update guide chat message:', error);
            }
        }

        if (updatePendingYuiGuideChatMessage(messageId, patch)) {
            scheduleYuiGuideChatMessageFlush(0);
        }
    }

    I.resetAppliedYuiGuideChatMessageIds = function resetAppliedYuiGuideChatMessageIds() {
        _pendingYuiGuideChatMessageIds.clear();
        _appliedYuiGuideChatMessageIds.clear();
    };

    I.clearYuiGuideChatMessages = function clearYuiGuideChatMessages() {
        if (!I.isStandaloneChatPage()) return;
        _pendingYuiGuideChatMessages = [];
        _pendingYuiGuideChatMessageIds.clear();
        _appliedYuiGuideChatMessageIds.clear();
        if (_yuiGuideChatFlushTimer) {
            I.clearYuiGuideChatFlushTimer();
        }
        var host = window.reactChatWindowHost;
        if (host && typeof host.clearGuideMessages === 'function') {
            try {
                host.clearGuideMessages();
            } catch (error) {
                console.warn('[YuiGuide] Failed to clear guide chat messages:', error);
            }
        }
    }
    // Legacy no-op retained only so callers outside this part (e.g. listeners-and-api)
    // do not throw; tutorial chat recovery uses Pet's in-memory bus replay buffer below
    // (zero localStorage writes, works across isolated /chat_full partitions).
    I.drainPendingYuiGuideChatBridgeQueue = function drainPendingYuiGuideChatBridgeQueue() {};

    // Cover an entire Yui tutorial round (cleared explicitly on clear / lifecycle_ended)
    // and match legacy queue depth (160). Group append + updates per messageId into one
    // atomic retention unit so an append can never expire or be evicted before its update.
    var YUI_GUIDE_CHAT_REPLAY_TTL_MS = 30 * 60 * 1000;
    var YUI_GUIDE_CHAT_REPLAY_MAX_ITEMS = 160;
    var _pendingYuiGuideChatReplay = [];

    function prunePendingYuiGuideChatReplay(now) {
        var cutoff = (typeof now === 'number' ? now : Date.now()) - YUI_GUIDE_CHAT_REPLAY_TTL_MS;
        if (!_pendingYuiGuideChatReplay.length) return;
        _pendingYuiGuideChatReplay = _pendingYuiGuideChatReplay.filter(function (entry) {
            return entry && entry.recordedAt >= cutoff;
        });
    }

    function mergeYuiGuideUpdatePayloads(previousPayload, nextPayload) {
        if (!previousPayload) {
            return nextPayload;
        }
        var prevPatch = previousPayload.patch && typeof previousPayload.patch === 'object'
            ? previousPayload.patch
            : null;
        var nextPatch = nextPayload.patch && typeof nextPayload.patch === 'object'
            ? nextPayload.patch
            : null;
        if (prevPatch && nextPatch) {
            return Object.assign({}, previousPayload, nextPayload, {
                patch: Object.assign({}, prevPatch, nextPatch)
            });
        }
        return nextPayload;
    }

    I.recordPendingYuiGuideChatReplay = function recordPendingYuiGuideChatReplay(message) {
        if (I.isStandaloneChatPage() || !message || typeof message !== 'object' || message.__nekoReplay === true) {
            return;
        }
        var action = message.action;
        if (action === 'yui_guide_clear_chat_messages' || action === 'yui_guide_tutorial_lifecycle_ended') {
            _pendingYuiGuideChatReplay = [];
            return;
        }
        if (action !== 'yui_guide_append_chat_message' && action !== 'yui_guide_update_chat_message') {
            return;
        }
        var now = Date.now();
        prunePendingYuiGuideChatReplay(now);
        var cloned = Object.assign({}, message);
        if (!Number.isFinite(cloned.timestamp)) {
            cloned.timestamp = now;
        }
        var entryMessageId = action === 'yui_guide_append_chat_message'
            ? String((cloned.message && cloned.message.id) || '')
            : String(cloned.messageId || '');

        // Group append and streaming updates for the same messageId into a single
        // retention/eviction unit with shared recordedAt; deduplicate identical
        // anonymous calls across postYuiGuideMessageToChat and channel.postMessage.
        var matched = false;
        for (var i = 0; i < _pendingYuiGuideChatReplay.length; i += 1) {
            var existing = _pendingYuiGuideChatReplay[i];
            if (!existing) continue;
            if (entryMessageId && existing.messageId === entryMessageId) {
                if (action === 'yui_guide_append_chat_message') {
                    existing.appendPayload = cloned;
                } else {
                    existing.updatePayload = mergeYuiGuideUpdatePayloads(existing.updatePayload, cloned);
                }
                existing.timestamp = cloned.timestamp;
                existing.recordedAt = now;
                matched = true;
                break;
            }
            if (!entryMessageId && !existing.messageId && existing.action === action && existing.timestamp === cloned.timestamp) {
                matched = true;
                break;
            }
        }
        if (!matched) {
            _pendingYuiGuideChatReplay.push({
                action: action,
                messageId: entryMessageId,
                appendPayload: action === 'yui_guide_append_chat_message' ? cloned : null,
                updatePayload: action === 'yui_guide_update_chat_message' ? cloned : null,
                timestamp: cloned.timestamp,
                recordedAt: now
            });
            if (_pendingYuiGuideChatReplay.length > YUI_GUIDE_CHAT_REPLAY_MAX_ITEMS) {
                _pendingYuiGuideChatReplay = _pendingYuiGuideChatReplay.slice(-YUI_GUIDE_CHAT_REPLAY_MAX_ITEMS);
            }
        }
    };

    I.replayPendingYuiGuideChatMessages = function replayPendingYuiGuideChatMessages() {
        if (I.isStandaloneChatPage()) return 0;
        prunePendingYuiGuideChatReplay(Date.now());
        if (!_pendingYuiGuideChatReplay.length) return 0;
        var replayed = 0;
        var lastAnonymousTs = 0;
        var electronBusActive = typeof I.isElectronCrossWindowBusActive === 'function'
            && I.isElectronCrossWindowBusActive();
        function emitReplayPayload(basePayload, hasMessageId) {
            if (!basePayload) return;
            var replayMsg = Object.assign({}, basePayload, { __nekoReplay: true });
            if (hasMessageId) {
                // Receiver deduplicates appends by _appliedYuiGuideChatMessageIds
                // and updates are idempotent, so bypassDedup prevents same-ms
                // multi-message bursts from being dropped on fresh/reloaded chats.
                replayMsg.bypassDedup = true;
            } else {
                var ts = Number(replayMsg.timestamp);
                if (!Number.isFinite(ts) || ts <= lastAnonymousTs) {
                    ts = lastAnonymousTs + 1;
                }
                lastAnonymousTs = ts;
                replayMsg.timestamp = ts;
            }
            var sent = I.postInterpageMessage(replayMsg, { targetScope: 'chat' });
            if (!electronBusActive) {
                try {
                    if (relayYuiGuideMessageToNative('chat', replayMsg)) {
                        sent = true;
                    }
                } catch (_) {}
            }
            if (sent) replayed += 1;
        }
        _pendingYuiGuideChatReplay.slice().forEach(function (entry) {
            if (!entry) return;
            var hasId = !!entry.messageId;
            if (entry.appendPayload) {
                emitReplayPayload(entry.appendPayload, hasId);
            }
            if (entry.updatePayload) {
                emitReplayPayload(entry.updatePayload, hasId);
            }
        });
        return replayed;
    };

    var _pendingIcebreakerBridgeActions = [];
    var _icebreakerBridgeFlushTimer = null;
    var _icebreakerBridgeFlushAttempts = 0;
    var _icebreakerBridgeAppendBarrier = Promise.resolve({
        messageId: '',
        succeeded: false
    });
    var ICEBREAKER_BRIDGE_FLUSH_MAX_ATTEMPTS = 50;

    function scheduleIcebreakerBridgeFlush(delay) {
        if (_icebreakerBridgeFlushTimer) return;
        _icebreakerBridgeFlushTimer = I.yuiGuideInterpageResources.setTimeout(
            flushPendingIcebreakerBridgeActions,
            typeof delay === 'number' ? delay : 0
        );
    }

    I.clearIcebreakerBridgeFlushTimer = function clearIcebreakerBridgeFlushTimer() {
        if (!_icebreakerBridgeFlushTimer) return;
        I.yuiGuideInterpageResources.clearTimeout(_icebreakerBridgeFlushTimer);
        _icebreakerBridgeFlushTimer = null;
    }

    function queueIcebreakerBridgeAction(action) {
        if (!action || !action.type) return;
        _pendingIcebreakerBridgeActions.push(action);
        scheduleIcebreakerBridgeFlush(0);
    }

    function flushPendingIcebreakerBridgeActions() {
        _icebreakerBridgeFlushTimer = null;
        if (!_pendingIcebreakerBridgeActions.length) {
            _icebreakerBridgeFlushAttempts = 0;
            return;
        }

        var host = window.reactChatWindowHost;
        if (!host || typeof host.appendMessage !== 'function') {
            if (_icebreakerBridgeFlushAttempts < ICEBREAKER_BRIDGE_FLUSH_MAX_ATTEMPTS) {
                _icebreakerBridgeFlushAttempts += 1;
                scheduleIcebreakerBridgeFlush(100);
            } else {
                console.warn('[NewUserIcebreaker] Chat host was not ready; dropped bridge actions:', _pendingIcebreakerBridgeActions.length);
                _pendingIcebreakerBridgeActions = [];
                _icebreakerBridgeFlushAttempts = 0;
            }
            return;
        }

        _icebreakerBridgeFlushAttempts = 0;
        var batch = _pendingIcebreakerBridgeActions.splice(0);
        var shouldOpenHost = false;
        batch.forEach(function (action) {
            try {
                if (action.type === 'append' && action.message) {
                    shouldOpenHost = true;
                    var appendResult;
                    try {
                        appendResult = host.appendMessage(action.message);
                    } catch (error) {
                        appendResult = Promise.reject(error);
                    }
                    var appendPromise = Promise.resolve(appendResult).then(function (result) {
                        if (!result) return false;
                        return waitForIcebreakerChatHostMounted(host).then(function () {
                            syncIcebreakerAssistantCompactCaption(action.message);
                            finalizeIcebreakerAssistantSubtitleTranslation(action.message);
                            return true;
                        });
                    }).catch(function (error) {
                        console.warn('[NewUserIcebreaker] Failed to append bridge message:', error);
                        return false;
                    });
                    // Full Chat lives in an isolated Electron partition. Its final
                    // handoff signal can arrive while appendMessage is still
                    // committing the preceding assistant bubble, so retain a
                    // cross-batch barrier for the semantic handoff below.
                    _icebreakerBridgeAppendBarrier = Promise.all([
                        _icebreakerBridgeAppendBarrier,
                        appendPromise
                    ]).then(function (results) {
                        return {
                            messageId: String(action.message.id || ''),
                            succeeded: results[1] === true
                        };
                    });
                } else if (action.type === 'set_prompt' && action.prompt && typeof host.setIcebreakerChoicePrompt === 'function') {
                    host.setIcebreakerChoicePrompt(action.prompt);
                    shouldOpenHost = true;
                } else if (action.type === 'clear_prompt' && action.sessionId && typeof host.clearIcebreakerChoicePrompt === 'function') {
                    host.clearIcebreakerChoicePrompt(action.sessionId);
                } else if (action.type === 'clear_prompt_source'
                        && action.source === 'new_user_icebreaker'
                        && typeof host.clearChoicePromptBySource === 'function') {
                    host.clearChoicePromptBySource(action.source, action.reason || 'icebreaker-bridge');
                } else if (action.type === 'galgame_handoff' && action.detail) {
                    (function (handoffDetail) {
                        Promise.resolve(_icebreakerBridgeAppendBarrier).then(function (appendStatus) {
                            if (!appendStatus || appendStatus.succeeded !== true) return;
                            if (appendStatus.messageId !== String(handoffDetail.messageId || '')) return;
                            window.dispatchEvent(new CustomEvent('neko:icebreaker-galgame-handoff', {
                                detail: handoffDetail
                            }));
                        }).catch(function (error) {
                            console.warn('[NewUserIcebreaker] Failed to dispatch GalGame handoff:', error);
                        });
                    })(action.detail);
                }
            } catch (error) {
                console.warn('[NewUserIcebreaker] Failed to apply bridge action:', action.type, error);
            }
        });
        if (shouldOpenHost && typeof host.openWindow === 'function') {
            try {
                host.openWindow();
            } catch (error) {
                console.warn('[NewUserIcebreaker] Failed to open chat host for bridge action:', error);
            }
        }
    }

    function appendIcebreakerChatMessage(message) {
        if (!I.isStandaloneChatPage()) return;
        queueIcebreakerBridgeAction({ type: 'append', message: message });
    }

    function setIcebreakerChoicePromptFromBroadcast(prompt) {
        if (!I.isStandaloneChatPage()) return;
        queueIcebreakerBridgeAction({ type: 'set_prompt', prompt: prompt });
    }

    function clearIcebreakerChoicePromptFromBroadcast(sessionId) {
        if (!I.isStandaloneChatPage()) return;
        queueIcebreakerBridgeAction({ type: 'clear_prompt', sessionId: String(sessionId || '') });
    }

    function clearIcebreakerChoicePromptSourceFromBroadcast(source, reason) {
        if (!I.isStandaloneChatPage()) return;
        if (String(source || '') !== 'new_user_icebreaker') return;
        queueIcebreakerBridgeAction({
            type: 'clear_prompt_source',
            source: String(source || ''),
            reason: String(reason || '')
        });
    }

    function dispatchIcebreakerGalgameHandoffFromBroadcast(detail) {
        if (!I.isStandaloneChatPage()) return;
        queueIcebreakerBridgeAction({
            type: 'galgame_handoff',
            detail: detail && typeof detail === 'object' ? detail : {}
        });
    }

    // Also defined in new-user-icebreaker.js for the local chat host path.
    function getIcebreakerMessageText(message) {
        var blocks = message && Array.isArray(message.blocks) ? message.blocks : [];
        for (var i = 0; i < blocks.length; i++) {
            if (blocks[i] && blocks[i].type === 'text') {
                var text = String(blocks[i].text || '').trim();
                if (text) return text;
            }
        }
        return '';
    }

    function syncIcebreakerAssistantCompactCaption(message) {
        if (!I.isStandaloneChatPage() || !message || message.role !== 'assistant') return;
        var line = getIcebreakerMessageText(message);
        if (!line) return;
        var turnId = String(message.turnId || message.id || ('icebreaker-turn-' + Date.now()));
        try {
            window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
                detail: {
                    turnId: turnId,
                    source: 'new_user_icebreaker'
                }
            }));
            window.dispatchEvent(new CustomEvent('neko-compact-caption-update', {
                detail: {
                    turnId: turnId,
                    segmentId: turnId + ':icebreaker',
                    text: line,
                    source: 'new_user_icebreaker'
                }
            }));
        } catch (error) {
            console.warn('[NewUserIcebreaker] compact caption sync failed:', error);
        }
    }

    function finalizeIcebreakerAssistantSubtitleTranslation(message) {
        if (!I.isStandaloneChatPage() || !message || message.role !== 'assistant') return;
        var line = getIcebreakerMessageText(message);
        if (!line) return;
        try {
            var bridge = window.subtitleBridge;
            if (!bridge || typeof bridge.finalizeTurnWithTranslation !== 'function') {
                return;
            }
            if (typeof bridge.beginTurn === 'function') {
                bridge.beginTurn({ latch: false });
            }
            var result = bridge.finalizeTurnWithTranslation(line);
            if (result && typeof result.catch === 'function') {
                result.catch(function (error) {
                    console.warn('[NewUserIcebreaker] subtitle translation failed:', error);
                });
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] subtitle translation failed:', error);
        }
    }

    function waitForIcebreakerChatHostMounted(host) {
        return new Promise(function (resolve) {
            var attempts = 0;
            function checkMounted() {
                var isMounted = false;
                try {
                    isMounted = !!(host && typeof host.isMounted === 'function' && host.isMounted());
                } catch (_) {}
                if (isMounted || attempts >= 100) {
                    I.yuiGuideInterpageResources.setTimeout(resolve, 0);
                    return;
                }
                attempts += 1;
                I.yuiGuideInterpageResources.setTimeout(checkMounted, 50);
            }
            checkMounted();
        });
    }

    I.isIcebreakerBridgeAction = function isIcebreakerBridgeAction(action) {
        return action === 'icebreaker_append_chat_message'
            || action === 'icebreaker_set_choice_prompt'
            || action === 'icebreaker_clear_choice_prompt'
            || action === 'icebreaker_clear_choice_prompt_source'
            || action === 'icebreaker_reset_session_state'
            || action === 'icebreaker_galgame_handoff'
            || action === 'icebreaker_choice_selected'
            || action === 'icebreaker_free_text_submitted';
    }

    var _pendingIcebreakerIdentityMessages = [];
    var ICEBREAKER_IDENTITY_QUEUE_MAX = 80;

    function queueIcebreakerBridgeMessageUntilIdentity(data) {
        if (!data || !I.isIcebreakerBridgeAction(data.action)) return;
        if (_pendingIcebreakerIdentityMessages.length >= ICEBREAKER_IDENTITY_QUEUE_MAX) {
            _pendingIcebreakerIdentityMessages.shift();
        }
        _pendingIcebreakerIdentityMessages.push(data);
    }

    I.flushPendingIcebreakerIdentityMessages = function flushPendingIcebreakerIdentityMessages() {
        if (!I.getCurrentLanlanName() || !_pendingIcebreakerIdentityMessages.length) {
            return false;
        }
        var batch = _pendingIcebreakerIdentityMessages.splice(0);
        batch.forEach(function (message) {
            I.handleIcebreakerBridgeData(message);
        });
        return true;
    };

    function schedulePendingIcebreakerIdentityFlush() {
        I.yuiGuideInterpageResources.setTimeout(function () {
            I.flushPendingIcebreakerIdentityMessages();
        }, 0);
    }

    function isIcebreakerBridgeForCurrentLanlan(data) {
        if (!data || !data.lanlan_name) return false;
        var currentName = I.getCurrentLanlanName();
        return !!currentName && data.lanlan_name === currentName;
    }

    I.handleIcebreakerBridgeData = function handleIcebreakerBridgeData(data) {
        if (!data || !data.action) return false;
        if (!I.isIcebreakerBridgeAction(data.action)) return false;
        // Main-process document reloads invalidate Pet's in-memory activeSession.
        // This reset is intentionally character-agnostic so retained compact/full
        // chat renderers cannot keep a terminal handoff that the new Pet cannot serve.
        if (data.action === 'icebreaker_reset_session_state') {
            if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
            clearIcebreakerChoicePromptSourceFromBroadcast(
                'new_user_icebreaker',
                data.reason || 'icebreaker-session-reset'
            );
            return true;
        }
        if (!data.lanlan_name) return false;
        if (!I.getCurrentLanlanName()) {
            // Full Chat 的 preload 队列会早于异步配置注入排空。身份未知时不能把
            // 首批 append / prompt 当成跨角色消息丢弃；配置就绪后再按原顺序去重处理。
            queueIcebreakerBridgeMessageUntilIdentity(data);
            return true;
        }
        if (!isIcebreakerBridgeForCurrentLanlan(data)) return false;
        switch (data.action) {
            case 'icebreaker_append_chat_message':
                if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
                appendIcebreakerChatMessage(data.message);
                return true;
            case 'icebreaker_set_choice_prompt':
                if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
                setIcebreakerChoicePromptFromBroadcast(data.prompt);
                return true;
            case 'icebreaker_clear_choice_prompt':
                if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
                clearIcebreakerChoicePromptFromBroadcast(data.sessionId);
                return true;
            case 'icebreaker_clear_choice_prompt_source':
                if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
                clearIcebreakerChoicePromptSourceFromBroadcast(data.source, data.reason);
                return true;
            case 'icebreaker_galgame_handoff':
                if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
                dispatchIcebreakerGalgameHandoffFromBroadcast(data.detail || data);
                return true;
            case 'icebreaker_choice_selected':
                if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
                if (!I.isStandaloneChatPage()) {
                    window.dispatchEvent(new CustomEvent('neko:icebreaker-choice-selected', {
                        detail: data.detail || data
                    }));
                }
                return true;
            case 'icebreaker_free_text_submitted':
                if (I.isDuplicateMessage(data.action, data.timestamp)) return true;
                if (!I.isStandaloneChatPage()) {
                    window.dispatchEvent(new CustomEvent('neko:icebreaker-free-text-submitted', {
                        detail: data.detail || data
                    }));
                }
                return true;
            default:
                return false;
        }
    }

    function handleIcebreakerStorageBridgeEvent(event) {
        if (!event || event.key !== I.ICEBREAKER_BRIDGE_STORAGE_KEY || !event.newValue) return;
        try {
            I.handleIcebreakerBridgeData(JSON.parse(event.newValue));
        } catch (error) {
            console.warn('[NewUserIcebreaker] storage bridge parse failed:', error);
        }
    }

    function handleIcebreakerElectronBridgeEvent(event) {
        var message = event && event.detail;
        if (!message || typeof message !== 'object') return;
        I.handleIcebreakerBridgeData(message);
    }

    I.postIcebreakerBridgeEvent = function postIcebreakerBridgeEvent(action, payload) {
        var message = Object.assign({
            action: action,
            lanlan_name: I.getCurrentLanlanName(),
            timestamp: Date.now()
        }, payload || {});
        var deliveredViaChannel = false;
        if (I.nekoBroadcastChannel && typeof I.nekoBroadcastChannel.postMessage === 'function') {
            try {
                var channelRes = I.nekoBroadcastChannel.postMessage(message);
                deliveredViaChannel = !(channelRes && typeof channelRes === 'object' && channelRes.ok === false);
            } catch (error) {
                console.warn('[NewUserIcebreaker] CrossWindowBus bridge post failed:', action, error);
            }
        }
        // Always notify window.nekoElectronIcebreakerBridge when present so the
        // Electron main process keeps stateful icebreakerReplayState up to date
        // for late-opened or compact<->full switched chat windows; receiver-side
        // handleIcebreakerBridgeData deduplicates by (action, timestamp).
        var deliveredViaElectron = false;
        try {
            var electronBridge = window.nekoElectronIcebreakerBridge;
            if (electronBridge && typeof electronBridge.send === 'function') {
                electronBridge.send(message);
                deliveredViaElectron = true;
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] Electron bridge post failed:', action, error);
        }
        if (!deliveredViaChannel && !deliveredViaElectron) {
            try {
                localStorage.setItem(I.ICEBREAKER_BRIDGE_STORAGE_KEY, JSON.stringify(message));
                setTimeout(function () {
                    try {
                        localStorage.removeItem(I.ICEBREAKER_BRIDGE_STORAGE_KEY);
                    } catch (_) {}
                }, 0);
            } catch (error) {
                console.warn('[NewUserIcebreaker] storage bridge post failed:', action, error);
            }
        }
    }

    I.postIcebreakerChoiceSelected = function postIcebreakerChoiceSelected(payload) {
        I.postIcebreakerBridgeEvent('icebreaker_choice_selected', payload || {});
    }

    I.postIcebreakerFreeTextSubmitted = function postIcebreakerFreeTextSubmitted(payload) {
        I.postIcebreakerBridgeEvent('icebreaker_free_text_submitted', payload || {});
    }

    function relayYuiGuideMessageToNative(target, message) {
        var bridge = window.nekoTutorialOverlay;
        if (!bridge || !message || typeof message !== 'object') {
            return false;
        }

        try {
            if (target === 'pet' && typeof bridge.relayToPet === 'function') {
                bridge.relayToPet(message);
                return true;
            }
            if (target === 'chat' && typeof bridge.relayToChat === 'function') {
                bridge.relayToChat(message);
                return true;
            }
        } catch (_) {}
        return false;
    }

    function isNativeTutorialOverlayAction(action) {
        return typeof action === 'string'
            && (action.indexOf('yui_guide_') === 0 || action === 'click_guide');
    }

    function normalizeYuiGuideBridgeMessage(action, payload) {
        var options = arguments.length > 2 ? arguments[2] : null;
        var message = action && typeof action === 'object'
            ? Object.assign({}, action)
            : Object.assign({}, payload || {}, {
                action: action
            });
        if (!message || !message.action) {
            return null;
        }
        if (!Number.isFinite(message.timestamp)) {
            message.timestamp = Date.now();
        }
        if (options && options.bypassDedup === true) {
            message.bypassDedup = true;
        }
        try {
            var canonicalRunId = I.resolveCanonicalYuiGuideBridgeRunId(message);
            if (canonicalRunId) {
                message.tutorialRunId = canonicalRunId;
                message.pcOverlayRunId = canonicalRunId;
            }
        } catch (_) {}
        return message;
    }

    I.postYuiGuideMessageToChat = function postYuiGuideMessageToChat(action, payload, options) {
        var outgoing = normalizeYuiGuideBridgeMessage(action, payload, options);
        if (!outgoing) {
            return false;
        }
        I.recordPendingYuiGuideChatReplay(outgoing);
        var posted = I.postInterpageMessage(outgoing, { targetScope: 'chat' });
        var electronBusActive = typeof I.isElectronCrossWindowBusActive === 'function'
            && I.isElectronCrossWindowBusActive();
        var skipNativeRelay = !!(options && options.skipNativeRelay === true);
        // On new Electron (nekoDesktopHost.bus), CrossWindowBus already reaches
        // compact and full chat windows; only tutorial overlay actions still
        // invoke native relay for main-process takeover/hotkey hooks. Legacy
        // desktops without nekoDesktopHost.bus retain native relay fallback
        // unless the caller opts out (e.g. avatar_capture_result, which is never
        // consumed on neko:tutorial-overlay-relay).
        if (!skipNativeRelay && (!electronBusActive || isNativeTutorialOverlayAction(outgoing.action))) {
            try {
                if (relayYuiGuideMessageToNative('chat', outgoing)) {
                    posted = true;
                }
            } catch (_) {}
        }
        return posted;
    }

    I.postYuiGuideMessageToPet = function postYuiGuideMessageToPet(action, payload, options) {
        var outgoing = normalizeYuiGuideBridgeMessage(action, payload, options);
        if (!outgoing) {
            return false;
        }
        var posted = I.postInterpageMessage(outgoing, { targetScope: 'pet' });
        var electronBusActive = typeof I.isElectronCrossWindowBusActive === 'function'
            && I.isElectronCrossWindowBusActive();
        if (!electronBusActive || isNativeTutorialOverlayAction(outgoing.action)) {
            try {
                if (relayYuiGuideMessageToNative('pet', outgoing)) {
                    posted = true;
                }
            } catch (_) {}
        }
        return posted;
    }

    function handleYuiGuideRelayedMessage(message) {
        if (!message || !message.action) {
            return false;
        }
        if (I.isYuiGuideLifecycleStartAction(message.action)) {
            I.openYuiGuidePcOverlayLifecycle(message);
        }
        if (
            I.yuiGuidePcOverlayLifecycleClosed
            && I.isYuiGuideLifecycleScopedAction(message.action)
        ) {
            return true;
        }
        if (!I.isYuiGuideMessageForCurrentLifecycle(message)) {
            return true;
        }
        if (
            message.action !== 'yui_guide_tutorial_lifecycle_ended'
            && I.isYuiGuideLifecycleScopedAction(message.action)
            && I.isYuiGuidePcOverlayRunEnded(message.tutorialRunId)
        ) {
            I.clearYuiGuidePcOverlayBridgeState('stale-after-lifecycle-ended', message.tutorialRunId || '');
            return true;
        }
        if (message.tutorialRunId && message.action !== 'yui_guide_tutorial_lifecycle_ended') {
            I.rememberYuiGuidePcOverlayRunId(message.tutorialRunId);
        }

        switch (message.action) {
            case 'yui_guide_append_chat_message': {
                I.appendYuiGuideChatMessage(message.message);
                return true;
            }
            case 'yui_guide_update_chat_message': {
                I.updateYuiGuideChatMessage(message.messageId, message.patch);
                return true;
            }
            case 'yui_guide_clear_chat_messages': {
                I.clearYuiGuideChatMessages();
                return true;
            }
            case 'yui_guide_tutorial_lifecycle_ended': {
                I.resetAppliedYuiGuideChatMessageIds();
                I.clearYuiGuidePcOverlayBridgeState(message.reason || 'tutorial-ended', message.tutorialRunId || '');
                return true;
            }
            case 'yui_guide_set_chat_buttons_disabled': {
                if (!I.isStandaloneChatPage() || !document.body) return true;
                I.applyYuiGuideChatLockState(message.disabled !== false);
                return true;
            }
            case 'yui_guide_set_chat_input_locked': {
                if (!I.isStandaloneChatPage()) return true;
                I.applyYuiGuideChatInputLocked(message.locked === true, message.reason || '');
                return true;
            }
            case 'yui_guide_set_compact_chat_fixed_layout': {
                if (!I.isStandaloneChatPage()) return true;
                I.applyYuiGuideCompactChatFixedLayout(message.fixed === true);
                return true;
            }
            case 'yui_guide_prepare_compact_chat': {
                if (!I.isStandaloneChatPage()) return true;
                // 原生 relay 与 BroadcastChannel 共用同一准备函数，保证两条传输路径行为一致。
                I.prepareYuiGuideCompactChatSurface(message);
                return true;
            }
            case 'yui_guide_restore_compact_chat': {
                if (!I.isStandaloneChatPage()) return true;
                // 形态恢复留在胶囊窗口执行，避免主页猜测 Electron 的真实折叠状态。
                I.restoreYuiGuideCompactChatSurface(message);
                return true;
            }
            case 'yui_guide_set_chat_spotlight': {
                if (!I.isStandaloneChatPage() || !document.body) return true;
                I.ensureYuiGuideExternalChatExpanded();
                var preserveSpotlightDuringResistance = message.preserveDuringResistance === true;
                I.applyYuiGuideChatSpotlight(message.kind || '', {
                    variant: typeof message.variant === 'string' ? message.variant : '',
                    preserveDuringResistance: preserveSpotlightDuringResistance,
                    pcOverlayRunId: I.getYuiGuidePcOverlayRunIdFromMessage(message)
                });
                I.scheduleYuiGuideChatInputSpotlightRetry(message.kind || '', I.getYuiGuidePcOverlayRunIdFromMessage(message));
                return true;
            }
            case 'yui_guide_set_chat_cursor': {
                if (!I.isStandaloneChatPage() || !document.body) return true;
                var expandedForCursor = I.ensureYuiGuideExternalChatExpanded();
                var cursorKind = message.kind || '';
                var cursorOptions = {
                    effect: message.effect || '',
                    effectDurationMs: Number.isFinite(message.effectDurationMs)
                        ? Math.max(0, Math.floor(message.effectDurationMs))
                        : 0,
                    durationMs: Number.isFinite(message.durationMs)
                        ? Math.max(0, Math.floor(message.durationMs))
                        : null,
                    targetIndex: Number.isFinite(message.targetIndex)
                        ? message.targetIndex
                        : 0,
                    freezePoint: message.freezePoint === true,
                    preservePcOverlayCursor: message.preservePcOverlayCursor === true,
                    pcOverlayRunId: I.getYuiGuidePcOverlayRunIdFromMessage(message),
                    timestamp: I.getYuiGuideBridgeMessageTimestamp(message)
                };
                var cursorApplied = I.applyYuiGuideChatCursor(cursorKind, cursorOptions);
                // applyYuiGuideChatCursor owns the request generation. Capture its resulting token so
                // the post-expansion retry remains current until a newer cursor command supersedes it.
                var cursorRequestToken = I.yuiGuideChatCursorRequestToken;
                var retryCursorOptions = cursorApplied && cursorOptions.effect === 'click'
                    ? Object.assign({}, cursorOptions, {
                        effect: '',
                        effectDurationMs: 0
                    })
                    : cursorOptions;
                if (expandedForCursor && cursorOptions.freezePoint !== true) {
                    window.setTimeout(function () {
                        if (cursorRequestToken !== I.yuiGuideChatCursorRequestToken) {
                            return;
                        }
                        I.applyYuiGuideChatCursor(cursorKind, retryCursorOptions);
                    }, 720);
                }
                return true;
            }
            case 'yui_guide_chat_cursor_anchor': {
                if (I.isStandaloneChatPage()) return true;
                var anchorX = Number(message.x);
                var anchorY = Number(message.y);
                if (!Number.isFinite(anchorX) || !Number.isFinite(anchorY)) {
                    return true;
                }
                try {
                    window.localStorage.setItem(I.YUI_GUIDE_EXTERNAL_CHAT_CURSOR_SCREEN_POINT_KEY, JSON.stringify({
                        x: anchorX,
                        y: anchorY,
                        kind: typeof message.kind === 'string' ? message.kind : '',
                        effect: typeof message.effect === 'string' ? message.effect : '',
                        source: message.source || 'external-chat',
                        settled: message.settled === true,
                        at: message.timestamp || Date.now()
                    }));
                } catch (_) {}
                window.dispatchEvent(new CustomEvent('neko:yui-guide:external-chat-cursor-anchor', {
                    detail: {
                        x: anchorX,
                        y: anchorY,
                        kind: typeof message.kind === 'string' ? message.kind : '',
                        effect: typeof message.effect === 'string' ? message.effect : '',
                        source: message.source || 'external-chat',
                        settled: message.settled === true,
                        timestamp: message.timestamp || Date.now()
                    }
                }));
                return true;
            }
            case 'yui_guide_set_avatar_tool_menu_open': {
                if (!I.isStandaloneChatPage()) return true;
                I.ensureYuiGuideExternalChatExpanded();
                I.applyYuiGuideAvatarToolMenuOpen(message.open === true, message.reason || '');
                return true;
            }
            case 'yui_guide_click_avatar_tool_button': {
                if (!I.isStandaloneChatPage()) return true;
                I.ensureYuiGuideExternalChatExpanded();
                clickYuiGuideAvatarToolButton(message.reason || '');
                return true;
            }
            case 'yui_guide_set_compact_history_open': {
                if (!I.isStandaloneChatPage()) return true;
                I.ensureYuiGuideExternalChatExpanded();
                I.applyYuiGuideCompactHistoryOpen(message.open === true, message.reason || '');
                return true;
            }
            case 'yui_guide_set_compact_tool_fan_open': {
                if (!I.isStandaloneChatPage()) return true;
                I.ensureYuiGuideExternalChatExpanded();
                I.applyYuiGuideCompactToolFanOpen(message.open === true, message.reason || '');
                return true;
            }
            case 'yui_guide_rotate_compact_tool_wheel': {
                if (!I.isStandaloneChatPage()) return true;
                I.ensureYuiGuideExternalChatExpanded();
                I.applyYuiGuideCompactToolWheelRotate(message);
                return true;
            }
            case 'yui_guide_set_compact_tool_wheel_index': {
                if (!I.isStandaloneChatPage()) return true;
                I.ensureYuiGuideExternalChatExpanded();
                I.applyYuiGuideCompactToolWheelIndex(message);
                return true;
            }
            case 'yui_guide_drag_chat_cursor': {
                if (!I.isStandaloneChatPage()) return true;
                I.ensureYuiGuideExternalChatExpanded();
                I.applyYuiGuideChatCursorDrag(message.kind || '', {
                    deltaX: Number(message.deltaX || 0),
                    deltaY: Number(message.deltaY || 0),
                    durationMs: Number.isFinite(Number(message.durationMs)) ? Number(message.durationMs) : undefined,
                    effect: message.effect || '',
                    effectDurationMs: Number(message.effectDurationMs || 0),
                    targetIndex: Number(message.targetIndex || 0)
                });
                return true;
            }
            case 'yui_guide_chat_ready': {
                if (I.isStandaloneChatPage()) return true;
                I.replayPendingYuiGuideChatMessages();
                window.dispatchEvent(new CustomEvent('neko:yui-guide:external-chat-ready', {
                    detail: {
                        timestamp: message.timestamp || Date.now()
                    }
                }));
                return true;
            }
            case 'yui_guide_compact_chat_ready': {
                if (I.isStandaloneChatPage()) return true;
                // 主页只接受当前 requestId 的回执，重启教程时不会误用上一轮迟到消息。
                window.dispatchEvent(new CustomEvent('neko:yui-guide:compact-chat-ready', {
                    detail: message
                }));
                return true;
            }
            case 'yui_guide_request_termination': {
                window.dispatchEvent(new CustomEvent('neko:yui-guide:remote-termination-request', {
                    detail: {
                        sourcePage: message.sourcePage || '',
                        targetPage: message.targetPage || '',
                        reason: message.reason || 'skip',
                        tutorialReason: message.tutorialReason || message.reason || 'skip',
                        timestamp: message.timestamp || Date.now()
                    }
                }));
                return true;
            }
            case 'yui_guide_overlay_skip_request': {
                if (I.isStandaloneChatPage()) return true;
                window.dispatchEvent(new CustomEvent('neko:yui-guide:desktop-skip-request', {
                    detail: {
                        source: message.source || 'wayland-tutorial-overlay',
                        tutorialRunId: message.tutorialRunId || '',
                        timestamp: message.timestamp || Date.now()
                    }
                }));
                return true;
            }
            default:
                return false;
        }
    }

    I.handleYuiGuideRelayedCustomEvent = function handleYuiGuideRelayedCustomEvent(event) {
        var message = event && event.detail;
        if (
            message
            && !I.shouldBypassYuiGuideMessageDedup(message.action, message)
            && I.isDuplicateMessage(message.action, message.timestamp)
        ) {
            return;
        }
        handleYuiGuideRelayedMessage(message);
    };

    I.handleYuiGuideRelayedWindowMessage = function handleYuiGuideRelayedWindowMessage(event) {
        var data = event && event.data;
        if (!data || data.__nekoTutorialOverlayRelay !== true) {
            return;
        }
        if (event.origin !== window.location.origin) {
            return;
        }
        var message = data.payload;
        if (
            message
            && !I.shouldBypassYuiGuideMessageDedup(message.action, message)
            && I.isDuplicateMessage(message.action, message.timestamp)
        ) {
            return;
        }
        handleYuiGuideRelayedMessage(message);
    };

    I.yuiGuideInterpageResources.addEventListener(
        window,
        'neko:electron-icebreaker-bridge',
        handleIcebreakerElectronBridgeEvent
    );
    window.__nekoIcebreakerBridgeReady = true;
    var pendingIcebreakerBridgeMessages = Array.isArray(window.__nekoPendingIcebreakerBridgeMessages)
        ? window.__nekoPendingIcebreakerBridgeMessages.splice(0)
        : [];
    pendingIcebreakerBridgeMessages.forEach(function (message) {
        I.handleIcebreakerBridgeData(message);
    });
    var desktopIcebreakerBridge = window.nekoElectronIcebreakerBridge;
    if (desktopIcebreakerBridge && typeof desktopIcebreakerBridge.send === 'function') {
        desktopIcebreakerBridge.send({ action: 'icebreaker_page_ready' });
    }
    I.yuiGuideInterpageResources.addEventListener(
        window,
        'neko:config-injected',
        schedulePendingIcebreakerIdentityFlush
    );
    if (window.pageConfigReady && typeof window.pageConfigReady.then === 'function') {
        window.pageConfigReady.then(schedulePendingIcebreakerIdentityFlush).catch(function () {});
    }

    I.yuiGuideInterpageResources.addEventListener(window, 'storage', handleIcebreakerStorageBridgeEvent);

    Object.assign(window.appInterpage, I.mod || {});
})();
