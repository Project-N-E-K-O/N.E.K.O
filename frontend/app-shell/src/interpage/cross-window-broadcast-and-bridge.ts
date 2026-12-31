/**
 * frontend/app-shell/src/interpage/cross-window-broadcast-and-bridge.ts
 * Cross-window transport posting, idle chat compact surface heartbeat & retry
 * lifecycle, Yui guide chat message queue & in-memory replay, new-user
 * icebreaker bridge, and native/DOM tutorial relay dispatch.
 *
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type {
    CrossWindowBusPublishResult,
    InterpagePostOptions,
    InterpageRuntime,
} from './bootstrap-resources-and-model-reload';

const YUI_GUIDE_CHAT_FLUSH_MAX_ATTEMPTS = 50;
const IDLE_CHAT_COMPACT_SURFACE_HEARTBEAT_MS = 1000;
const YUI_GUIDE_APPLIED_IDS_MAX = 256;
// Cover an entire Yui tutorial round (cleared explicitly on clear / lifecycle_ended)
// and match legacy queue depth (160). Group append + updates per messageId into one
// atomic retention unit so an append can never expire or be evicted before its update.
const YUI_GUIDE_CHAT_REPLAY_TTL_MS = 30 * 60 * 1000;
const YUI_GUIDE_CHAT_REPLAY_MAX_ITEMS = 160;
const ICEBREAKER_BRIDGE_FLUSH_MAX_ATTEMPTS = 50;
const ICEBREAKER_IDENTITY_QUEUE_MAX = 80;

interface YuiGuideReplayEntry {
    action: string;
    messageId: string;
    appendPayload: Record<string, any> | null;
    updatePayload: Record<string, any> | null;
    timestamp: number;
    recordedAt: number;
}

export function initCrossWindowBroadcastAndBridge(rt: InterpageRuntime): void {
    rt.nekoBroadcastChannel = null;
    rt._isRelayingYuiGuideHandoffSent = false;

    let _pendingYuiGuideChatMessages: Record<string, any>[] = [];
    let _yuiGuideChatFlushTimer: number | null = null;
    let _yuiGuideChatFlushAttempts = 0;

    let idleChatCompactSurfaceHeartbeatTimer = 0;
    let idleChatCompactSurfaceLastPayload: Record<string, any> | null = null;
    let idleChatCompactSurfaceStateRetryTimer = 0;
    let idleChatCompactSurfaceStateRetryPayload: Record<string, any> | null = null;
    let idleChatCompactSurfaceStateRetryGeneration = 0;
    let idleChatCompactSurfaceTerminalWatermark: Record<string, any> | null = null;

    function nextIdleChatLifecycleSequence(): number {
        let sequence = Number(window.__nekoIdleChatLifecycleSequence);
        if (!Number.isSafeInteger(sequence) || sequence < 0 || sequence >= Number.MAX_SAFE_INTEGER) {
            sequence = 0;
        }
        sequence += 1;
        window.__nekoIdleChatLifecycleSequence = sequence;
        return sequence;
    }

    function watchAsyncPublishAck(
        result: CrossWindowBusPublishResult | void,
        onAsyncFailure?: (result: { ok?: boolean; reason?: string }) => void,
    ): void {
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

    const TRANSIENT_YUI_GUIDE_PUBLISH_FAILURE_REASONS: Record<string, boolean> = {
        'bus-destroyed': true,
        'ipc-publish-failed': true,
        'post-message-failed': true,
        'transport-unavailable': true
    };

    function isTransientYuiGuidePublishFailure(result: unknown): boolean {
        return !!(
            result
            && typeof result === 'object'
            && (result as { ok?: unknown }).ok === false
            && typeof (result as { reason?: unknown }).reason === 'string'
            && Object.prototype.hasOwnProperty.call(
                TRANSIENT_YUI_GUIDE_PUBLISH_FAILURE_REASONS,
                (result as { reason: string }).reason
            )
        );
    }

    let lastInterpagePostDetail: { ok: boolean; transientFailure: boolean; reason: string } | null = null;

    function recordInterpagePostDetail(ok: boolean, transientFailure: boolean, reason: string): boolean {
        lastInterpagePostDetail = { ok, transientFailure, reason };
        return ok;
    }

    function postInterpageMessage(
        message: Record<string, any> | null | undefined,
        options?: InterpagePostOptions,
    ): boolean {
        if (!message || typeof message !== 'object') {
            return recordInterpagePostDetail(false, false, 'invalid-message');
        }
        const normalizedOptions = options || {};
        if (rt.nekoBroadcastChannel && typeof rt.nekoBroadcastChannel.postMessage === 'function') {
            try {
                const channelResult = normalizedOptions.targetScope
                    ? rt.nekoBroadcastChannel.postMessage(message, normalizedOptions)
                    : rt.nekoBroadcastChannel.postMessage(message);
                if (
                    channelResult
                    && typeof channelResult === 'object'
                    && Object.prototype.hasOwnProperty.call(channelResult, 'ok')
                ) {
                    if (channelResult.ok === true) {
                        watchAsyncPublishAck(channelResult, normalizedOptions.onAsyncFailure);
                        return recordInterpagePostDetail(true, false, '');
                    }
                    if (
                        channelResult.reason
                        && channelResult.reason !== 'transport-unavailable'
                        && channelResult.reason !== 'bus-destroyed'
                    ) {
                        return recordInterpagePostDetail(
                            false,
                            isTransientYuiGuidePublishFailure(channelResult),
                            String(channelResult.reason)
                        );
                    }
                } else {
                    return recordInterpagePostDetail(true, false, '');
                }
            } catch (_) {
                // Fall through to CrossWindowBus / opener fallback when channel is temporarily unavailable.
            }
        }
        const bus = typeof rt.getCrossWindowBus === 'function' ? rt.getCrossWindowBus() : null;
        if (bus && typeof bus.publish === 'function') {
            const busResult = bus.publish(rt.INTERPAGE_BUS_TOPIC || 'interpage', message, {
                targetScope: normalizedOptions.targetScope || 'others'
            });
            if (busResult && busResult.ok === true) {
                watchAsyncPublishAck(busResult, normalizedOptions.onAsyncFailure);
                return recordInterpagePostDetail(true, false, '');
            }
            if (
                busResult
                && busResult.reason
                && busResult.reason !== 'transport-unavailable'
                && busResult.reason !== 'bus-destroyed'
            ) {
                return recordInterpagePostDetail(
                    false,
                    isTransientYuiGuidePublishFailure(busResult),
                    String(busResult.reason)
                );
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
                return recordInterpagePostDetail(true, false, '');
            } catch (_) {
                return recordInterpagePostDetail(false, true, 'post-message-failed');
            }
        }
        return recordInterpagePostDetail(false, true, 'transport-unavailable');
    }

    function stopIdleChatCompactSurfaceHeartbeat(): void {
        if (!idleChatCompactSurfaceHeartbeatTimer) return;
        rt.yuiGuideInterpageResources.clearInterval(idleChatCompactSurfaceHeartbeatTimer);
        idleChatCompactSurfaceHeartbeatTimer = 0;
    }

    function stopIdleChatCompactSurfaceStateRetry(): void {
        idleChatCompactSurfaceStateRetryGeneration += 1;
        if (idleChatCompactSurfaceStateRetryTimer) {
            rt.yuiGuideInterpageResources.clearTimeout(idleChatCompactSurfaceStateRetryTimer);
        }
        idleChatCompactSurfaceStateRetryTimer = 0;
        idleChatCompactSurfaceStateRetryPayload = null;
    }

    function isIdleChatCompactSurfaceLifecycleNewer(
        candidate: Record<string, any> | null | undefined,
        current: Record<string, any> | null | undefined,
    ): boolean {
        const candidateTimestamp = Number(candidate && candidate.timestamp);
        const currentTimestamp = Number(current && current.timestamp);
        if (
            !Number.isFinite(candidateTimestamp) || candidateTimestamp <= 0
            || !Number.isFinite(currentTimestamp) || currentTimestamp <= 0
        ) {
            return false;
        }
        if (candidateTimestamp !== currentTimestamp) return candidateTimestamp > currentTimestamp;
        const candidateSequence = Number(candidate && candidate.lifecycleSequence);
        const currentSequence = Number(current && current.lifecycleSequence);
        return (
            Number.isSafeInteger(candidateSequence) && candidateSequence > 0
            && Number.isSafeInteger(currentSequence) && currentSequence > 0
            && candidateSequence > currentSequence
        );
    }

    function canResumeIdleChatCompactSurfaceLifecycle(
        payload: Record<string, any> | null | undefined,
    ): boolean {
        return !idleChatCompactSurfaceTerminalWatermark
            || isIdleChatCompactSurfaceLifecycleNewer(payload, idleChatCompactSurfaceTerminalWatermark);
    }

    function resumeIdleChatCompactSurfaceLifecycle(
        payload: Record<string, any> | null | undefined,
    ): boolean {
        if (!canResumeIdleChatCompactSurfaceLifecycle(payload)) return false;
        const wasUnavailable = !!idleChatCompactSurfaceTerminalWatermark;
        idleChatCompactSurfaceTerminalWatermark = null;
        stopIdleChatCompactSurfaceStateRetry();
        if (
            wasUnavailable
            && idleChatCompactSurfaceLastPayload
            && idleChatCompactSurfaceLastPayload.available === false
        ) {
            idleChatCompactSurfaceLastPayload = null;
        }
        return wasUnavailable;
    }

    function handleIdleChatCompactSurfaceAsyncPublishFailure(payload: Record<string, any> | null | undefined): void {
        if (!payload || typeof payload !== 'object') return;
        if (payload.available === false) {
            if (idleChatCompactSurfaceTerminalWatermark === payload) {
                scheduleIdleChatCompactSurfaceStateRetry(payload);
            }
            return;
        }
        if (
            idleChatCompactSurfaceLastPayload === payload
            && canResumeIdleChatCompactSurfaceLifecycle(payload)
        ) {
            scheduleIdleChatCompactSurfaceStateRetry(payload);
        }
    }

    function tryPostIdleChatCompactSurfaceStateRetry(): boolean {
        const pendingPayload = idleChatCompactSurfaceStateRetryPayload;
        if (!pendingPayload) return true;
        if (
            pendingPayload.available !== false
            && !canResumeIdleChatCompactSurfaceLifecycle(pendingPayload)
        ) {
            stopIdleChatCompactSurfaceStateRetry();
            return true;
        }
        if (!postInterpageMessage(pendingPayload, {
            onAsyncFailure: function () {
                handleIdleChatCompactSurfaceAsyncPublishFailure(pendingPayload);
            }
        })) {
            return false;
        }
        if (pendingPayload.available !== false) {
            resumeIdleChatCompactSurfaceLifecycle(pendingPayload);
        } else {
            stopIdleChatCompactSurfaceStateRetry();
        }
        syncIdleChatCompactSurfaceHeartbeat(pendingPayload);
        return true;
    }

    function scheduleIdleChatCompactSurfaceStateRetry(payload: Record<string, any> | null | undefined): void {
        idleChatCompactSurfaceStateRetryPayload = payload || null;
        if (!idleChatCompactSurfaceStateRetryPayload || idleChatCompactSurfaceStateRetryTimer) return;
        const generation = ++idleChatCompactSurfaceStateRetryGeneration;
        idleChatCompactSurfaceStateRetryTimer = rt.yuiGuideInterpageResources.setTimeout(function () {
            if (generation !== idleChatCompactSurfaceStateRetryGeneration) return;
            idleChatCompactSurfaceStateRetryTimer = 0;
            const pendingPayload = idleChatCompactSurfaceStateRetryPayload;
            if (!pendingPayload) return;
            if (pendingPayload.available !== false && !isIdleChatSurfaceAvailable()) {
                postIdleChatCompactSurfaceUnavailable('retry-window-hidden');
                return;
            }
            if (!tryPostIdleChatCompactSurfaceStateRetry()) {
                scheduleIdleChatCompactSurfaceStateRetry(pendingPayload);
            }
        }, IDLE_CHAT_COMPACT_SURFACE_HEARTBEAT_MS);
    }

    function isIdleChatSurfaceAvailable(): boolean {
        const bridge = window.nekoChatWindow;
        if (bridge && typeof bridge.isIdleTargetAvailable === 'function') {
            try {
                return bridge.isIdleTargetAvailable() === true;
            } catch (_) {
                return false;
            }
        }
        return !document.hidden;
    }

    function startIdleChatCompactSurfaceHeartbeat(): void {
        if (idleChatCompactSurfaceHeartbeatTimer) return;
        idleChatCompactSurfaceHeartbeatTimer = rt.yuiGuideInterpageResources.setInterval(function () {
            if (idleChatCompactSurfaceStateRetryPayload) {
                const pendingPayload = idleChatCompactSurfaceStateRetryPayload;
                if (pendingPayload.available !== false && !isIdleChatSurfaceAvailable()) {
                    postIdleChatCompactSurfaceUnavailable('heartbeat-window-hidden');
                    return;
                }
                if (!tryPostIdleChatCompactSurfaceStateRetry()) {
                    scheduleIdleChatCompactSurfaceStateRetry(pendingPayload);
                }
                return;
            }
            if (!isIdleChatSurfaceAvailable()) {
                postIdleChatCompactSurfaceUnavailable('heartbeat-window-hidden');
                return;
            }
            if (
                !rt.nekoBroadcastChannel
                || !idleChatCompactSurfaceLastPayload
                || idleChatCompactSurfaceLastPayload.available === false
                || !idleChatCompactSurfaceLastPayload.visible
                || !idleChatCompactSurfaceLastPayload.screenRect
            ) {
                stopIdleChatCompactSurfaceHeartbeat();
                return;
            }
            postInterpageMessage(Object.assign({}, idleChatCompactSurfaceLastPayload, {
                lanlan_name: rt.getCurrentCharacterName(),
                timestamp: Date.now(),
                heartbeat: true
            }));
        }, IDLE_CHAT_COMPACT_SURFACE_HEARTBEAT_MS);
    }

    function syncIdleChatCompactSurfaceHeartbeat(payload: Record<string, any> | null | undefined): void {
        idleChatCompactSurfaceLastPayload = payload || null;
        if (payload && payload.available !== false && payload.visible && payload.screenRect) {
            startIdleChatCompactSurfaceHeartbeat();
            return;
        }
        stopIdleChatCompactSurfaceHeartbeat();
    }

    function normalizeIdleChatCompactSurfaceScreenRect(detail: Record<string, any> | null | undefined) {
        if (!detail || typeof detail !== 'object') return null;
        const rect = Object.prototype.hasOwnProperty.call(detail, 'screenRect')
            ? detail.screenRect
            : detail;
        if (!rect || typeof rect !== 'object') return null;
        const left = Number(rect.left);
        const top = Number(rect.top);
        const width = Number(rect.width);
        const height = Number(rect.height);
        if (
            !Number.isFinite(left) || !Number.isFinite(top)
            || !Number.isFinite(width) || !Number.isFinite(height)
            || width <= 0 || height <= 0
        ) {
            return null;
        }
        return { left: left, top: top, width: width, height: height };
    }

    function postIdleChatCompactSurfaceState(detail: Record<string, any> | null | undefined): boolean {
        const available = !!(
            (!detail || detail.available !== false)
            && isIdleChatSurfaceAvailable()
        );
        const screenRect = available ? normalizeIdleChatCompactSurfaceScreenRect(detail) : null;
        const payload = {
            action: 'idle_chat_compact_surface_state',
            source: 'chat-window',
            lanlan_name: rt.getCurrentCharacterName(),
            reason: detail && typeof detail.reason === 'string' ? detail.reason : '',
            available: available,
            visible: !!screenRect,
            screenRect: screenRect,
            resizeActive: !!(detail && detail.resizeActive),
            dragging: !!(detail && detail.dragging),
            timestamp: Date.now(),
            lifecycleSequence: nextIdleChatLifecycleSequence()
        };
        if (payload.available === false) {
            idleChatCompactSurfaceTerminalWatermark = payload;
        }
        if (payload.available !== false && !canResumeIdleChatCompactSurfaceLifecycle(payload)) {
            return false;
        }
        const posted = postInterpageMessage(payload, {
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
            resumeIdleChatCompactSurfaceLifecycle(payload);
        } else {
            stopIdleChatCompactSurfaceStateRetry();
        }
        syncIdleChatCompactSurfaceHeartbeat(payload);
        return posted;
    }

    function postIdleChatCompactSurfaceUnavailable(reason?: string): boolean | undefined {
        let supersededRecovery = false;
        if (idleChatCompactSurfaceStateRetryPayload) {
            if (idleChatCompactSurfaceStateRetryPayload.available === false) {
                const pendingPayload = idleChatCompactSurfaceStateRetryPayload;
                const postedPending = tryPostIdleChatCompactSurfaceStateRetry();
                if (!postedPending) scheduleIdleChatCompactSurfaceStateRetry(pendingPayload);
                return postedPending;
            }
            // A newer unavailable state supersedes an undelivered recovery.
            stopIdleChatCompactSurfaceStateRetry();
            supersededRecovery = true;
        }
        if (
            !supersededRecovery
            && idleChatCompactSurfaceLastPayload
            && idleChatCompactSurfaceLastPayload.available === false
            && !idleChatCompactSurfaceHeartbeatTimer
            && !idleChatCompactSurfaceStateRetryTimer
        ) {
            return;
        }
        return postIdleChatCompactSurfaceState({
            available: false,
            screenRect: null,
            reason: reason || 'window-hidden'
        });
    }

    function scheduleYuiGuideChatMessageFlush(delay?: number): void {
        if (_yuiGuideChatFlushTimer) return;
        _yuiGuideChatFlushTimer = rt.yuiGuideInterpageResources.setTimeout(
            flushPendingYuiGuideChatMessages,
            typeof delay === 'number' ? delay : 0
        );
    }

    function clearYuiGuideChatFlushTimer(): void {
        if (!_yuiGuideChatFlushTimer) return;
        rt.yuiGuideInterpageResources.clearTimeout(_yuiGuideChatFlushTimer);
        _yuiGuideChatFlushTimer = null;
    }

    const _pendingYuiGuideChatMessageIds = new Set<string>();
    const _appliedYuiGuideChatMessageIds = new Set<string>();

    function getYuiGuideMessageId(message: Record<string, any> | null | undefined): string {
        return message && message.id !== undefined && message.id !== null ? String(message.id) : '';
    }

    function flushPendingYuiGuideChatMessages(): void {
        _yuiGuideChatFlushTimer = null;
        if (!_pendingYuiGuideChatMessages.length) {
            _yuiGuideChatFlushAttempts = 0;
            return;
        }

        const host = window.reactChatWindowHost;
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
        const batch = _pendingYuiGuideChatMessages.splice(0);
        batch.forEach(function (message) {
            const msgId = getYuiGuideMessageId(message);
            if (msgId) {
                _pendingYuiGuideChatMessageIds.delete(msgId);
            }
            try {
                const appendResult = host.appendMessage!(message);
                if (msgId && appendResult !== null && appendResult !== false) {
                    _appliedYuiGuideChatMessageIds.add(msgId);
                    if (_appliedYuiGuideChatMessageIds.size > YUI_GUIDE_APPLIED_IDS_MAX) {
                        const oldest = _appliedYuiGuideChatMessageIds.values().next().value;
                        if (oldest !== undefined) {
                            _appliedYuiGuideChatMessageIds.delete(oldest);
                        }
                    }
                }
            } catch (error) {
                console.warn('[YuiGuide] Failed to append guide chat message:', error);
            }
        });

        if (typeof host.openWindow === 'function') {
            try {
                host.openWindow({ source: 'tutorial' });
            } catch (error) {
                console.warn('[YuiGuide] Failed to open guide chat window:', error);
            }
        }
    }

    function appendYuiGuideChatMessage(message: Record<string, any> | null | undefined): void {
        if (!rt.isStandaloneChatPage()) return;
        if (!message || typeof message !== 'object') return;
        const msgId = getYuiGuideMessageId(message);
        if (msgId) {
            if (_appliedYuiGuideChatMessageIds.has(msgId) || _pendingYuiGuideChatMessageIds.has(msgId)) return;
            _pendingYuiGuideChatMessageIds.add(msgId);
        }
        _pendingYuiGuideChatMessages.push(message);
        scheduleYuiGuideChatMessageFlush(0);
    }

    function updatePendingYuiGuideChatMessage(
        messageId: unknown,
        patch: Record<string, any> | null | undefined,
    ): boolean {
        const targetId = String(messageId || '');
        if (!targetId || !patch || typeof patch !== 'object') {
            return false;
        }

        let updated = false;
        _pendingYuiGuideChatMessages = _pendingYuiGuideChatMessages.map(function (message) {
            if (!message || String(message.id) !== targetId) {
                return message;
            }
            updated = true;
            return Object.assign({}, message, patch);
        });
        return updated;
    }

    function updateYuiGuideChatMessage(
        messageId: unknown,
        patch: Record<string, any> | null | undefined,
    ): void {
        if (!rt.isStandaloneChatPage()) return;
        if (!messageId || !patch || typeof patch !== 'object') return;

        const host = window.reactChatWindowHost;
        if (host && typeof host.updateMessage === 'function') {
            try {
                const handled = host.updateMessage(messageId, patch);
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

    function resetAppliedYuiGuideChatMessageIds(): void {
        _pendingYuiGuideChatMessageIds.clear();
        _appliedYuiGuideChatMessageIds.clear();
    }

    function clearYuiGuideChatMessages(): void {
        if (!rt.isStandaloneChatPage()) return;
        _pendingYuiGuideChatMessages = [];
        _pendingYuiGuideChatMessageIds.clear();
        _appliedYuiGuideChatMessageIds.clear();
        if (_yuiGuideChatFlushTimer) {
            clearYuiGuideChatFlushTimer();
        }
        const host = window.reactChatWindowHost;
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
    function drainPendingYuiGuideChatBridgeQueue(): void {}

    let _pendingYuiGuideChatReplay: YuiGuideReplayEntry[] = [];

    function prunePendingYuiGuideChatReplay(now?: number): void {
        const cutoff = (typeof now === 'number' ? now : Date.now()) - YUI_GUIDE_CHAT_REPLAY_TTL_MS;
        if (!_pendingYuiGuideChatReplay.length) return;
        _pendingYuiGuideChatReplay = _pendingYuiGuideChatReplay.filter(function (entry) {
            return !!entry && entry.recordedAt >= cutoff;
        });
    }

    function mergeYuiGuideUpdatePayloads(
        previousPayload: Record<string, any> | null,
        nextPayload: Record<string, any>,
    ): Record<string, any> {
        if (!previousPayload) {
            return nextPayload;
        }
        const prevPatch = previousPayload.patch && typeof previousPayload.patch === 'object'
            ? previousPayload.patch
            : null;
        const nextPatch = nextPayload.patch && typeof nextPayload.patch === 'object'
            ? nextPayload.patch
            : null;
        if (prevPatch && nextPatch) {
            return Object.assign({}, previousPayload, nextPayload, {
                patch: Object.assign({}, prevPatch, nextPatch)
            });
        }
        return nextPayload;
    }

    function hasPendingYuiGuideChatReplayMessage(message: Record<string, any> | null | undefined): boolean {
        if (rt.isStandaloneChatPage() || !message || typeof message !== 'object' || message.__nekoReplay === true) {
            return false;
        }
        if (message.action !== 'yui_guide_update_chat_message') {
            return false;
        }
        const entryMessageId = String(message.messageId || '');
        if (!entryMessageId) {
            return false;
        }
        prunePendingYuiGuideChatReplay(Date.now());
        for (let i = 0; i < _pendingYuiGuideChatReplay.length; i += 1) {
            const existing = _pendingYuiGuideChatReplay[i];
            if (existing && existing.messageId === entryMessageId) {
                return true;
            }
        }
        return false;
    }

    function recordPendingYuiGuideChatReplay(message: Record<string, any> | null | undefined): void {
        if (rt.isStandaloneChatPage() || !message || typeof message !== 'object' || message.__nekoReplay === true) {
            return;
        }
        const action = message.action;
        if (action === 'yui_guide_clear_chat_messages' || action === 'yui_guide_tutorial_lifecycle_ended') {
            _pendingYuiGuideChatReplay = [];
            return;
        }
        if (action !== 'yui_guide_append_chat_message' && action !== 'yui_guide_update_chat_message') {
            return;
        }
        const now = Date.now();
        prunePendingYuiGuideChatReplay(now);
        const cloned = Object.assign({}, message);
        if (!Number.isFinite(cloned.timestamp)) {
            cloned.timestamp = now;
        }
        const entryMessageId = action === 'yui_guide_append_chat_message'
            ? String((cloned.message && cloned.message.id) || '')
            : String(cloned.messageId || '');

        // Group append and streaming updates for the same messageId into a single
        // retention/eviction unit with shared recordedAt; deduplicate identical
        // anonymous calls across postYuiGuideMessageToChat and channel.postMessage.
        let matched = false;
        for (let i = 0; i < _pendingYuiGuideChatReplay.length; i += 1) {
            const existing = _pendingYuiGuideChatReplay[i];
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
    }

    function replayPendingYuiGuideChatMessages(): number {
        if (rt.isStandaloneChatPage()) return 0;
        prunePendingYuiGuideChatReplay(Date.now());
        if (!_pendingYuiGuideChatReplay.length) return 0;
        let replayed = 0;
        let lastAnonymousTs = 0;
        const electronBusActive = typeof rt.isElectronCrossWindowBusActive === 'function'
            && rt.isElectronCrossWindowBusActive();
        function emitReplayPayload(basePayload: Record<string, any> | null, hasMessageId: boolean) {
            if (!basePayload) return;
            const replayMsg = Object.assign({}, basePayload, { __nekoReplay: true });
            if (hasMessageId) {
                // Receiver deduplicates appends by _appliedYuiGuideChatMessageIds
                // and updates are idempotent, so bypassDedup prevents same-ms
                // multi-message bursts from being dropped on fresh/reloaded chats.
                replayMsg.bypassDedup = true;
            } else {
                let ts = Number(replayMsg.timestamp);
                if (!Number.isFinite(ts) || ts <= lastAnonymousTs) {
                    ts = lastAnonymousTs + 1;
                }
                lastAnonymousTs = ts;
                replayMsg.timestamp = ts;
            }
            let sent = postInterpageMessage(replayMsg, { targetScope: 'chat' });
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
            const hasId = !!entry.messageId;
            if (entry.appendPayload) {
                emitReplayPayload(entry.appendPayload, hasId);
            }
            if (entry.updatePayload) {
                emitReplayPayload(entry.updatePayload, hasId);
            }
        });
        return replayed;
    }

    let _pendingIcebreakerBridgeActions: Record<string, any>[] = [];
    let _icebreakerBridgeFlushTimer: number | null = null;
    let _icebreakerBridgeFlushAttempts = 0;
    let _icebreakerBridgeAppendBarrier: Promise<{ messageId: string; succeeded: boolean }> = Promise.resolve({
        messageId: '',
        succeeded: false
    });

    function scheduleIcebreakerBridgeFlush(delay?: number): void {
        if (_icebreakerBridgeFlushTimer) return;
        _icebreakerBridgeFlushTimer = rt.yuiGuideInterpageResources.setTimeout(
            flushPendingIcebreakerBridgeActions,
            typeof delay === 'number' ? delay : 0
        );
    }

    function clearIcebreakerBridgeFlushTimer(): void {
        if (!_icebreakerBridgeFlushTimer) return;
        rt.yuiGuideInterpageResources.clearTimeout(_icebreakerBridgeFlushTimer);
        _icebreakerBridgeFlushTimer = null;
    }

    function queueIcebreakerBridgeAction(action: Record<string, any>): void {
        if (!action || !action.type) return;
        _pendingIcebreakerBridgeActions.push(action);
        scheduleIcebreakerBridgeFlush(0);
    }

    function flushPendingIcebreakerBridgeActions(): void {
        _icebreakerBridgeFlushTimer = null;
        if (!_pendingIcebreakerBridgeActions.length) {
            _icebreakerBridgeFlushAttempts = 0;
            return;
        }

        const host = window.reactChatWindowHost;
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
        const batch = _pendingIcebreakerBridgeActions.splice(0);
        let shouldOpenHost = false;
        batch.forEach(function (action) {
            try {
                if (action.type === 'append' && action.message) {
                    // Story turns share normal chat history across renderers. Receiving
                    // one must never reopen the chat or unhide the other renderer.
                    if (!action.message.icebreaker?.storySessionId) shouldOpenHost = true;
                    let appendResult: any;
                    try {
                        appendResult = host.appendMessage!(action.message);
                    } catch (error) {
                        appendResult = Promise.reject(error);
                    }
                    const appendPromise = Promise.resolve(appendResult).then(function (result) {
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
                    if (!action.prompt.story && !String(action.prompt.sessionId).startsWith('icebreaker-yui15-')) {
                        shouldOpenHost = true;
                    }
                } else if (action.type === 'clear_prompt' && action.sessionId && typeof host.clearIcebreakerChoicePrompt === 'function') {
                    if (action.retryRequestId) host.clearIcebreakerChoicePrompt(action.sessionId, { retryRequestId: action.retryRequestId });
                    else host.clearIcebreakerChoicePrompt(action.sessionId);
                } else if (
                    action.type === 'clear_prompt_source'
                    && action.source === 'new_user_icebreaker'
                    && typeof host.clearChoicePromptBySource === 'function'
                ) {
                    host.clearChoicePromptBySource(action.source, action.reason || 'icebreaker-bridge');
                } else if (action.type === 'galgame_handoff' && action.detail) {
                    const handoffDetail = action.detail;
                    Promise.resolve(_icebreakerBridgeAppendBarrier).then(function (appendStatus) {
                        if (!appendStatus || appendStatus.succeeded !== true) return;
                        if (appendStatus.messageId !== String(handoffDetail.messageId || '')) return;
                        window.dispatchEvent(new CustomEvent('neko:icebreaker-galgame-handoff', {
                            detail: handoffDetail
                        }));
                    }).catch(function (error) {
                        console.warn('[NewUserIcebreaker] Failed to dispatch GalGame handoff:', error);
                    });
                }
            } catch (error) {
                console.warn('[NewUserIcebreaker] Failed to apply bridge action:', action.type, error);
            }
        });
        if (shouldOpenHost && typeof host.openWindow === 'function') {
            try {
                host.openWindow({ source: 'tutorial' });
            } catch (error) {
                console.warn('[NewUserIcebreaker] Failed to open chat host for bridge action:', error);
            }
        }
    }

    function appendIcebreakerChatMessage(message: Record<string, any>): void {
        if (!rt.isStandaloneChatPage()) return;
        // Register the recording as soon as its complete message arrives.
        // Waiting for the mounted chat history could miss a short first cue.
        if (message?.role === 'assistant' && message.icebreaker?.seatSessionId) {
            window.dispatchEvent(new CustomEvent('neko:yui15-seat-caption', { detail: { message } }));
        }
        queueIcebreakerBridgeAction({ type: 'append', message: message });
    }

    function setIcebreakerChoicePromptFromBroadcast(prompt: any): void {
        if (!rt.isStandaloneChatPage()) return;
        queueIcebreakerBridgeAction({ type: 'set_prompt', prompt: prompt });
    }

    function clearIcebreakerChoicePromptFromBroadcast(sessionId: unknown, retryRequestId?: unknown): void {
        if (!rt.isStandaloneChatPage()) return;
        queueIcebreakerBridgeAction({
            type: 'clear_prompt', sessionId: String(sessionId || ''),
            retryRequestId: typeof retryRequestId === 'string' ? retryRequestId : undefined
        });
    }

    function clearIcebreakerChoicePromptSourceFromBroadcast(source: unknown, reason: unknown): void {
        if (!rt.isStandaloneChatPage()) return;
        if (String(source || '') !== 'new_user_icebreaker') return;
        queueIcebreakerBridgeAction({
            type: 'clear_prompt_source',
            source: String(source || ''),
            reason: String(reason || '')
        });
    }

    function dispatchIcebreakerGalgameHandoffFromBroadcast(detail: any): void {
        if (!rt.isStandaloneChatPage()) return;
        queueIcebreakerBridgeAction({
            type: 'galgame_handoff',
            detail: detail && typeof detail === 'object' ? detail : {}
        });
    }

    // Also defined in new-user-icebreaker.js for the local chat host path.
    function getIcebreakerMessageText(message: Record<string, any> | null | undefined): string {
        const blocks = message && Array.isArray(message.blocks) ? message.blocks : [];
        for (let i = 0; i < blocks.length; i++) {
            if (blocks[i] && blocks[i].type === 'text') {
                const text = String(blocks[i].text || '').trim();
                if (text) return text;
            }
        }
        return '';
    }

    function syncIcebreakerAssistantCompactCaption(message: Record<string, any> | null | undefined): void {
        if (!rt.isStandaloneChatPage() || !message || message.role !== 'assistant') return;
        const line = getIcebreakerMessageText(message);
        if (!line) return;
        const turnId = String(message.turnId || message.id || ('icebreaker-turn-' + Date.now()));
        try {
            // Match the pet window. A local seat clip owns its performance without
            // creating a second assistant lifecycle in the standalone chat.
            const meta = message.icebreaker;
            // Story lines already have a readable heading. A second compact
            // caption can outlive the panel and replay an earlier question.
            if (meta?.storySessionId) return;
            const clip = meta?.seatClip;
            const recordedSeat = Number.isInteger(clip) && clip >= 1601 && clip <= 1606
                && meta.source === 'new_user_icebreaker' && meta.day === '1'
                && meta.nodeId === 'seat-' + clip && meta.voiceKey === '0-' + clip;
            if (recordedSeat && typeof meta.seatSessionId === 'string' &&
                meta.seatSessionId.startsWith('icebreaker-day1-candy-')) return;
            if (!recordedSeat) {
                window.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {
                    detail: {
                        turnId: turnId,
                        source: 'new_user_icebreaker'
                    }
                }));
            }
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

    function finalizeIcebreakerAssistantSubtitleTranslation(message: Record<string, any> | null | undefined): void {
        if (!rt.isStandaloneChatPage() || !message || message.role !== 'assistant') return;
        const line = getIcebreakerMessageText(message);
        if (!line) return;
        try {
            const bridge = window.subtitleBridge;
            if (!bridge || typeof bridge.finalizeTurnWithTranslation !== 'function') {
                return;
            }
            if (typeof bridge.beginTurn === 'function') {
                bridge.beginTurn({ latch: false });
            }
            const result = bridge.finalizeTurnWithTranslation(line);
            if (result && typeof result.catch === 'function') {
                result.catch(function (error: unknown) {
                    console.warn('[NewUserIcebreaker] subtitle translation failed:', error);
                });
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] subtitle translation failed:', error);
        }
    }

    function waitForIcebreakerChatHostMounted(host: Record<string, any> | null | undefined): Promise<void> {
        return new Promise(function (resolve) {
            let attempts = 0;
            function checkMounted() {
                let isMounted = false;
                try {
                    isMounted = !!(host && typeof host.isMounted === 'function' && host.isMounted());
                } catch (_) {}
                if (isMounted || attempts >= 100) {
                    rt.yuiGuideInterpageResources.setTimeout(resolve, 0);
                    return;
                }
                attempts += 1;
                rt.yuiGuideInterpageResources.setTimeout(checkMounted, 50);
            }
            checkMounted();
        });
    }

    function isIcebreakerBridgeAction(action: unknown): boolean {
        return action === 'icebreaker_append_chat_message'
            || action === 'icebreaker_set_choice_prompt'
            || action === 'icebreaker_clear_choice_prompt'
            || action === 'icebreaker_clear_choice_prompt_source'
            || action === 'icebreaker_reset_session_state'
            || action === 'icebreaker_galgame_handoff'
            || action === 'icebreaker_choice_selected'
            || action === 'icebreaker_free_text_submitted';
    }

    const _pendingIcebreakerIdentityMessages: Record<string, any>[] = [];

    function queueIcebreakerBridgeMessageUntilIdentity(data: Record<string, any>): void {
        if (!data || !isIcebreakerBridgeAction(data.action)) return;
        if (_pendingIcebreakerIdentityMessages.length >= ICEBREAKER_IDENTITY_QUEUE_MAX) {
            _pendingIcebreakerIdentityMessages.shift();
        }
        _pendingIcebreakerIdentityMessages.push(data);
    }

    function flushPendingIcebreakerIdentityMessages(): boolean {
        if (!rt.getCurrentCharacterName() || !_pendingIcebreakerIdentityMessages.length) {
            return false;
        }
        const batch = _pendingIcebreakerIdentityMessages.splice(0);
        batch.forEach(function (message) {
            handleIcebreakerBridgeData(message);
        });
        return true;
    }

    function schedulePendingIcebreakerIdentityFlush(): void {
        rt.yuiGuideInterpageResources.setTimeout(function () {
            flushPendingIcebreakerIdentityMessages();
        }, 0);
    }

    function isIcebreakerBridgeForCurrentCharacter(data: Record<string, any> | null | undefined): boolean {
        if (!data || !data.lanlan_name) return false;
        const currentName = rt.getCurrentCharacterName();
        return !!currentName && data.lanlan_name === currentName;
    }

    function handleIcebreakerBridgeData(data: Record<string, any> | null | undefined): boolean {
        if (!data || !data.action) return false;
        if (!isIcebreakerBridgeAction(data.action)) return false;
        // Main-process document reloads invalidate Pet's in-memory activeSession.
        // This reset is intentionally character-agnostic so retained compact/full
        // chat renderers cannot keep a terminal handoff that the new Pet cannot serve.
        if (data.action === 'icebreaker_reset_session_state') {
            if (rt.isDuplicateMessage(data.action, data.timestamp)) return true;
            clearIcebreakerChoicePromptSourceFromBroadcast(
                'new_user_icebreaker',
                data.reason || 'icebreaker-session-reset'
            );
            return true;
        }
        if (!data.lanlan_name) return false;
        if (!rt.getCurrentCharacterName()) {
            // Full Chat 的 preload 队列会早于异步配置注入排空。身份未知时不能把
            // 首批 append / prompt 当成跨角色消息丢弃；配置就绪后再按原顺序去重处理。
            queueIcebreakerBridgeMessageUntilIdentity(data);
            return true;
        }
        if (!isIcebreakerBridgeForCurrentCharacter(data)) return false;
        switch (data.action) {
            case 'icebreaker_append_chat_message':
                if (rt.isDuplicateMessage(data.action, data.timestamp)) return true;
                appendIcebreakerChatMessage(data.message);
                return true;
            case 'icebreaker_set_choice_prompt':
                if (rt.isDuplicateMessage(data.action, data.timestamp, data.prompt?.story?.turn)) return true;
                setIcebreakerChoicePromptFromBroadcast(data.prompt);
                return true;
            case 'icebreaker_clear_choice_prompt':
                if (rt.isDuplicateMessage(data.action, data.timestamp)) return true;
                clearIcebreakerChoicePromptFromBroadcast(data.sessionId, data.retryRequestId);
                return true;
            case 'icebreaker_clear_choice_prompt_source':
                if (rt.isDuplicateMessage(data.action, data.timestamp)) return true;
                clearIcebreakerChoicePromptSourceFromBroadcast(data.source, data.reason);
                return true;
            case 'icebreaker_galgame_handoff':
                if (rt.isDuplicateMessage(data.action, data.timestamp)) return true;
                dispatchIcebreakerGalgameHandoffFromBroadcast(data.detail || data);
                return true;
            case 'icebreaker_choice_selected':
                if (rt.isDuplicateMessage(data.action, data.timestamp, data.detail?.storyTurn ?? data.storyTurn)) return true;
                if (!rt.isStandaloneChatPage()) {
                    window.dispatchEvent(new CustomEvent('neko:icebreaker-choice-selected', {
                        detail: data.detail || data
                    }));
                }
                return true;
            case 'icebreaker_free_text_submitted':
                if (rt.isDuplicateMessage(data.action, data.timestamp, data.detail?.storyTurn ?? data.storyTurn)) return true;
                if (!rt.isStandaloneChatPage()) {
                    window.dispatchEvent(new CustomEvent('neko:icebreaker-free-text-submitted', {
                        detail: data.detail || data
                    }));
                }
                return true;
            default:
                return false;
        }
    }

    function handleIcebreakerStorageBridgeEvent(event: any): void {
        if (!event || event.key !== rt.ICEBREAKER_BRIDGE_STORAGE_KEY || !event.newValue) return;
        try {
            handleIcebreakerBridgeData(JSON.parse(event.newValue));
        } catch (error) {
            console.warn('[NewUserIcebreaker] storage bridge parse failed:', error);
        }
    }

    function handleIcebreakerElectronBridgeEvent(event: any): void {
        const message = event && event.detail;
        if (!message || typeof message !== 'object') return;
        handleIcebreakerBridgeData(message);
    }

    function postIcebreakerBridgeEvent(action: string, payload?: Record<string, any>): void {
        const message = Object.assign({
            action: action,
            lanlan_name: rt.getCurrentCharacterName(),
            timestamp: Date.now()
        }, payload || {});
        let deliveredViaChannel = false;
        if (rt.nekoBroadcastChannel && typeof rt.nekoBroadcastChannel.postMessage === 'function') {
            try {
                const channelRes = rt.nekoBroadcastChannel.postMessage(message);
                deliveredViaChannel = !(channelRes && typeof channelRes === 'object' && channelRes.ok === false);
            } catch (error) {
                console.warn('[NewUserIcebreaker] CrossWindowBus bridge post failed:', action, error);
            }
        }
        // Always notify window.nekoElectronIcebreakerBridge when present so the
        // Electron main process keeps stateful icebreakerReplayState up to date
        // for late-opened or compact<->full switched chat windows; receiver-side
        // handleIcebreakerBridgeData deduplicates by (action, timestamp).
        let deliveredViaElectron = false;
        try {
            const electronBridge = window.nekoElectronIcebreakerBridge;
            if (electronBridge && typeof electronBridge.send === 'function') {
                electronBridge.send(message);
                deliveredViaElectron = true;
            }
        } catch (error) {
            console.warn('[NewUserIcebreaker] Electron bridge post failed:', action, error);
        }
        if (!deliveredViaChannel && !deliveredViaElectron) {
            try {
                localStorage.setItem(rt.ICEBREAKER_BRIDGE_STORAGE_KEY, JSON.stringify(message));
                setTimeout(function () {
                    try {
                        localStorage.removeItem(rt.ICEBREAKER_BRIDGE_STORAGE_KEY);
                    } catch (_) {}
                }, 0);
            } catch (error) {
                console.warn('[NewUserIcebreaker] storage bridge post failed:', action, error);
            }
        }
    }

    function postIcebreakerChoiceSelected(payload?: Record<string, any>): void {
        postIcebreakerBridgeEvent('icebreaker_choice_selected', payload || {});
    }

    function postIcebreakerFreeTextSubmitted(payload?: Record<string, any>): void {
        postIcebreakerBridgeEvent('icebreaker_free_text_submitted', payload || {});
    }

    function relayYuiGuideMessageToNative(target: 'pet' | 'chat', message: Record<string, any>): boolean {
        const bridge = window.nekoTutorialOverlay;
        if (!bridge || !message || typeof message !== 'object') {
            return false;
        }

        try {
            if (target === 'pet' && typeof bridge.relayToPet === 'function') {
                const petRes = bridge.relayToPet(message) as unknown;
                return petRes !== false && !(petRes && typeof petRes === 'object' && (petRes as { ok?: unknown }).ok === false);
            }
            if (target === 'chat' && typeof bridge.relayToChat === 'function') {
                const chatRes = bridge.relayToChat(message) as unknown;
                return chatRes !== false && !(chatRes && typeof chatRes === 'object' && (chatRes as { ok?: unknown }).ok === false);
            }
        } catch (_) {}
        return false;
    }

    function isNativeTutorialOverlayAction(action: unknown): boolean {
        return typeof action === 'string'
            && (action.indexOf('yui_guide_') === 0 || action === 'click_guide');
    }

    function normalizeYuiGuideBridgeMessage(
        action: string | Record<string, any>,
        payload?: Record<string, any>,
        options?: InterpagePostOptions,
    ): Record<string, any> | null {
        const message: Record<string, any> = action && typeof action === 'object'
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
        // A withdrawal can precede a successor's start. Its explicit run
        // belongs to the original request and cannot republish that run.
        if (message.action === 'yui_guide_compact_chat_ready' && message.tutorialRunId) return message;
        try {
            const canonicalRunId = rt.resolveCanonicalYuiGuideBridgeRunId(message);
            if (canonicalRunId) {
                message.tutorialRunId = canonicalRunId;
                message.pcOverlayRunId = canonicalRunId;
            }
        } catch (_) {}
        return message;
    }

    function postYuiGuideMessageToChat(
        action: string | Record<string, any>,
        payload?: Record<string, any>,
        options?: InterpagePostOptions,
    ): boolean {
        const outgoing = normalizeYuiGuideBridgeMessage(action, payload, options);
        if (!outgoing) {
            return false;
        }
        lastInterpagePostDetail = null;
        let posted = postInterpageMessage(outgoing, { targetScope: 'chat' });
        const postDetail = lastInterpagePostDetail as { ok: boolean; transientFailure: boolean; reason: string } | null;
        const permanentRejection = !posted && (!postDetail || !postDetail.transientFailure);
        const electronBusActive = typeof rt.isElectronCrossWindowBusActive === 'function'
            && rt.isElectronCrossWindowBusActive();
        const skipNativeRelay = !!(options && options.skipNativeRelay === true);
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
        const isClearAction = outgoing.action === 'yui_guide_clear_chat_messages'
            || outgoing.action === 'yui_guide_tutorial_lifecycle_ended';
        // Invariant:
        // 1. Unadopted first-frame appends rejected on transport failure must NOT enter
        //    replay (chat-performance.js falls back to showGuideBubble on false return;
        //    replaying an unadopted 1-char streaming stub later causes duplicate ghosts).
        // 2. Permanent CrossWindowBus validation rejections (payload-too-large,
        //    unserializable-payload, etc.) must NEVER merge into replay, or a single bad
        //    update would poison subsequent replays of valid prior/final updates.
        // 3. Transient transport failures on updates for an already-adopted stream DO
        //    update the replay entry so a recovering /chat replays the finalized frame.
        const isTrackedStreamUpdate = !posted
            && !permanentRejection
            && !isClearAction
            && hasPendingYuiGuideChatReplayMessage(outgoing);
        if ((posted && !permanentRejection) || isClearAction || isTrackedStreamUpdate) {
            recordPendingYuiGuideChatReplay(outgoing);
        }
        return posted;
    }

    function postYuiGuideMessageToPet(
        action: string | Record<string, any>,
        payload?: Record<string, any>,
        options?: InterpagePostOptions,
    ): boolean {
        const outgoing = normalizeYuiGuideBridgeMessage(action, payload, options);
        if (!outgoing) {
            return false;
        }
        let relayed = false;
        const posted = postInterpageMessage(outgoing, {
            targetScope: 'pet',
            // A late bus error cannot revoke an independent native delivery.
            onAsyncFailure: options?.onAsyncFailure && (result => {
                if (!relayed) options.onAsyncFailure?.(result);
            }),
        });
        const electronBusActive = typeof rt.isElectronCrossWindowBusActive === 'function'
            && rt.isElectronCrossWindowBusActive();
        if (!electronBusActive || isNativeTutorialOverlayAction(outgoing.action)) {
            try {
                relayed = relayYuiGuideMessageToNative('pet', outgoing);
            } catch (_) {}
        }
        return posted || relayed;
    }

    function handleYuiGuideRelayedMessage(message: Record<string, any> | null | undefined): boolean {
        if (!message || !message.action) {
            return false;
        }
        if (message.action === 'yui_guide_compact_chat_heartbeat') {
            rt.noteYuiGuideHeartbeat(message);
            return true;
        }
        if (rt.isYuiGuideLifecycleStartAction(message.action) && !rt.openYuiGuidePcOverlayLifecycle(message)) {
            return true;
        }
        if (
            rt.yuiGuidePcOverlayLifecycleClosed
            && rt.isYuiGuideLifecycleScopedAction(message.action)
        ) {
            return true;
        }
        if (!rt.isYuiGuideMessageForCurrentLifecycle(message)) {
            return true;
        }
        if (
            message.action !== 'yui_guide_tutorial_lifecycle_ended'
            && rt.isYuiGuideLifecycleScopedAction(message.action)
            && rt.isYuiGuidePcOverlayRunEnded(message.tutorialRunId)
        ) {
            rt.clearYuiGuidePcOverlayBridgeState('stale-after-lifecycle-ended', message.tutorialRunId || '');
            return true;
        }
        // The home page validates the request and run. A stale receipt must
        // not change the stored run ID before that check.
        if (message.action === 'yui_guide_compact_chat_ready') {
            if (!rt.isStandaloneChatPage()) {
                window.dispatchEvent(new CustomEvent('neko:yui-guide:compact-chat-ready', { detail: message }));
            }
            return true;
        }
        if (message.tutorialRunId && message.action !== 'yui_guide_tutorial_lifecycle_ended') {
            rt.rememberYuiGuidePcOverlayRunId(message.tutorialRunId);
        }

        switch (message.action) {
            case 'yui_guide_append_chat_message': {
                appendYuiGuideChatMessage(message.message);
                return true;
            }
            case 'yui_guide_update_chat_message': {
                updateYuiGuideChatMessage(message.messageId, message.patch);
                return true;
            }
            case 'yui_guide_clear_chat_messages': {
                clearYuiGuideChatMessages();
                return true;
            }
            case 'yui_guide_tutorial_lifecycle_ended': {
                resetAppliedYuiGuideChatMessageIds();
                rt.clearYuiGuidePcOverlayBridgeState(message.reason || 'tutorial-ended', message.tutorialRunId || '');
                return true;
            }
            case 'yui_guide_set_chat_buttons_disabled': {
                if (!rt.isStandaloneChatPage() || !document.body) return true;
                rt.applyYuiGuideChatLockState(message.disabled !== false);
                return true;
            }
            case 'yui_guide_set_chat_input_locked': {
                if (!rt.isStandaloneChatPage()) return true;
                rt.applyYuiGuideChatInputLocked(message.locked === true, message.reason || '');
                return true;
            }
            case 'yui_guide_set_compact_chat_fixed_layout': {
                if (!rt.isStandaloneChatPage()) return true;
                rt.applyYuiGuideCompactChatFixedLayout(message.fixed === true);
                return true;
            }
            case 'yui_guide_prepare_compact_chat': {
                if (!rt.isStandaloneChatPage()) return true;
                // 原生 relay 与 BroadcastChannel 共用同一准备函数，保证两条传输路径行为一致。
                rt.prepareYuiGuideCompactChatSurface(message);
                return true;
            }
            case 'yui_guide_restore_compact_chat': {
                if (!rt.isStandaloneChatPage()) return true;
                // 形态恢复留在胶囊窗口执行，避免主页猜测 Electron 的真实折叠状态。
                rt.restoreYuiGuideCompactChatSurface(message);
                return true;
            }
            case 'yui_guide_set_chat_spotlight': {
                if (!rt.isStandaloneChatPage() || !document.body) return true;
                rt.ensureYuiGuideExternalChatExpanded();
                const preserveSpotlightDuringResistance = message.preserveDuringResistance === true;
                rt.applyYuiGuideChatSpotlight(message.kind || '', {
                    variant: typeof message.variant === 'string' ? message.variant : '',
                    preserveDuringResistance: preserveSpotlightDuringResistance,
                    pcOverlayRunId: rt.getYuiGuidePcOverlayRunIdFromMessage(message)
                });
                rt.scheduleYuiGuideChatInputSpotlightRetry(message.kind || '', rt.getYuiGuidePcOverlayRunIdFromMessage(message));
                return true;
            }
            case 'yui_guide_set_chat_cursor': {
                if (!rt.isStandaloneChatPage() || !document.body) return true;
                const expandedForCursor = rt.ensureYuiGuideExternalChatExpanded();
                const cursorKind = message.kind || '';
                const cursorOptions = {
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
                    pcOverlayRunId: rt.getYuiGuidePcOverlayRunIdFromMessage(message),
                    timestamp: rt.getYuiGuideBridgeMessageTimestamp(message)
                };
                const cursorApplied = rt.applyYuiGuideChatCursor(cursorKind, cursorOptions);
                // applyYuiGuideChatCursor owns the request generation. Capture its resulting token so
                // the post-expansion retry remains current until a newer cursor command supersedes it.
                const cursorRequestToken = rt.yuiGuideChatCursorRequestToken;
                const retryCursorOptions = cursorApplied && cursorOptions.effect === 'click'
                    ? Object.assign({}, cursorOptions, {
                        effect: '',
                        effectDurationMs: 0
                    })
                    : cursorOptions;
                if (expandedForCursor && cursorOptions.freezePoint !== true) {
                    window.setTimeout(function () {
                        if (cursorRequestToken !== rt.yuiGuideChatCursorRequestToken) {
                            return;
                        }
                        rt.applyYuiGuideChatCursor(cursorKind, retryCursorOptions);
                    }, 720);
                }
                return true;
            }
            case 'yui_guide_chat_cursor_anchor': {
                if (rt.isStandaloneChatPage()) return true;
                const anchorX = Number(message.x);
                const anchorY = Number(message.y);
                if (!Number.isFinite(anchorX) || !Number.isFinite(anchorY)) {
                    return true;
                }
                try {
                    window.localStorage.setItem(rt.YUI_GUIDE_EXTERNAL_CHAT_CURSOR_SCREEN_POINT_KEY, JSON.stringify({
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
                if (!rt.isStandaloneChatPage()) return true;
                rt.ensureYuiGuideExternalChatExpanded();
                rt.applyYuiGuideAvatarToolMenuOpen(message.open === true, message.reason || '');
                return true;
            }
            case 'yui_guide_click_avatar_tool_button': {
                if (!rt.isStandaloneChatPage()) return true;
                rt.handleYuiGuideClickAvatarToolButtonCommand(message);
                return true;
            }
            case 'yui_guide_set_compact_history_open': {
                if (!rt.isStandaloneChatPage()) return true;
                rt.ensureYuiGuideExternalChatExpanded();
                rt.applyYuiGuideCompactHistoryOpen(message.open === true, message.reason || '');
                return true;
            }
            case 'yui_guide_set_compact_tool_drawer_open':
            case 'yui_guide_set_compact_tool_fan_open': {
                if (!rt.isStandaloneChatPage()) return true;
                rt.ensureYuiGuideExternalChatExpanded();
                rt.applyYuiGuideCompactToolDrawerOpen(message.open === true, message.reason || '');
                return true;
            }
            case 'yui_guide_drag_chat_cursor': {
                if (!rt.isStandaloneChatPage()) return true;
                rt.ensureYuiGuideExternalChatExpanded();
                rt.applyYuiGuideChatCursorDrag(message.kind || '', {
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
                if (rt.isStandaloneChatPage()) return true;
                replayPendingYuiGuideChatMessages();
                window.dispatchEvent(new CustomEvent('neko:yui-guide:external-chat-ready', {
                    detail: {
                        timestamp: message.timestamp || Date.now()
                    }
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
                if (rt.isStandaloneChatPage()) return true;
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

    function handleYuiGuideRelayedCustomEvent(event: any): void {
        const message = event && event.detail;
        if (
            message
            && !rt.shouldBypassYuiGuideMessageDedup(message.action, message)
            && rt.isDuplicateMessage(message.action, message.timestamp)
        ) {
            return;
        }
        handleYuiGuideRelayedMessage(message);
    }

    function handleYuiGuideRelayedWindowMessage(event: any): void {
        const data = event && event.data;
        if (!data || data.__nekoTutorialOverlayRelay !== true) {
            return;
        }
        if (event.origin !== window.location.origin) {
            return;
        }
        const message = data.payload;
        if (
            message
            && !rt.shouldBypassYuiGuideMessageDedup(message.action, message)
            && rt.isDuplicateMessage(message.action, message.timestamp)
        ) {
            return;
        }
        handleYuiGuideRelayedMessage(message);
    }

    function bindIcebreakerBridgeRuntime(): void {
        rt.yuiGuideInterpageResources.addEventListener(
            window,
            'neko:electron-icebreaker-bridge',
            handleIcebreakerElectronBridgeEvent
        );
        window.__nekoIcebreakerBridgeReady = true;
        const pendingIcebreakerBridgeMessages = Array.isArray(window.__nekoPendingIcebreakerBridgeMessages)
            ? window.__nekoPendingIcebreakerBridgeMessages.splice(0)
            : [];
        pendingIcebreakerBridgeMessages.forEach(function (message) {
            handleIcebreakerBridgeData(message);
        });
        const desktopIcebreakerBridge = window.nekoElectronIcebreakerBridge;
        if (desktopIcebreakerBridge && typeof desktopIcebreakerBridge.send === 'function') {
            desktopIcebreakerBridge.send({ action: 'icebreaker_page_ready' });
        }
        rt.yuiGuideInterpageResources.addEventListener(
            window,
            'neko:config-injected',
            schedulePendingIcebreakerIdentityFlush
        );
        if (window.pageConfigReady && typeof window.pageConfigReady.then === 'function') {
            window.pageConfigReady.then(schedulePendingIcebreakerIdentityFlush).catch(function () {});
        }

        rt.yuiGuideInterpageResources.addEventListener(window, 'storage', handleIcebreakerStorageBridgeEvent);
    }

    rt.nextIdleChatLifecycleSequence = nextIdleChatLifecycleSequence;
    rt.isTransientYuiGuidePublishFailure = isTransientYuiGuidePublishFailure;
    rt.postInterpageMessage = postInterpageMessage;
    rt.stopIdleChatCompactSurfaceHeartbeat = stopIdleChatCompactSurfaceHeartbeat;
    rt.stopIdleChatCompactSurfaceStateRetry = stopIdleChatCompactSurfaceStateRetry;
    rt.canResumeIdleChatCompactSurfaceLifecycle = canResumeIdleChatCompactSurfaceLifecycle;
    rt.resumeIdleChatCompactSurfaceLifecycle = resumeIdleChatCompactSurfaceLifecycle;
    rt.isIdleChatSurfaceAvailable = isIdleChatSurfaceAvailable;
    rt.postIdleChatCompactSurfaceState = postIdleChatCompactSurfaceState;
    rt.postIdleChatCompactSurfaceUnavailable = postIdleChatCompactSurfaceUnavailable;
    rt.clearYuiGuideChatFlushTimer = clearYuiGuideChatFlushTimer;
    rt.appendYuiGuideChatMessage = appendYuiGuideChatMessage;
    rt.updateYuiGuideChatMessage = updateYuiGuideChatMessage;
    rt.resetAppliedYuiGuideChatMessageIds = resetAppliedYuiGuideChatMessageIds;
    rt.clearYuiGuideChatMessages = clearYuiGuideChatMessages;
    rt.drainPendingYuiGuideChatBridgeQueue = drainPendingYuiGuideChatBridgeQueue;
    rt.hasPendingYuiGuideChatReplayMessage = hasPendingYuiGuideChatReplayMessage;
    rt.recordPendingYuiGuideChatReplay = recordPendingYuiGuideChatReplay;
    rt.replayPendingYuiGuideChatMessages = replayPendingYuiGuideChatMessages;
    rt.clearIcebreakerBridgeFlushTimer = clearIcebreakerBridgeFlushTimer;
    rt.isIcebreakerBridgeAction = isIcebreakerBridgeAction;
    rt.flushPendingIcebreakerIdentityMessages = flushPendingIcebreakerIdentityMessages;
    rt.handleIcebreakerBridgeData = handleIcebreakerBridgeData;
    rt.postIcebreakerBridgeEvent = postIcebreakerBridgeEvent;
    rt.postIcebreakerChoiceSelected = postIcebreakerChoiceSelected;
    rt.postIcebreakerFreeTextSubmitted = postIcebreakerFreeTextSubmitted;
    rt.postYuiGuideMessageToChat = postYuiGuideMessageToChat;
    rt.postYuiGuideMessageToPet = postYuiGuideMessageToPet;
    rt.handleYuiGuideRelayedCustomEvent = handleYuiGuideRelayedCustomEvent;
    rt.handleYuiGuideRelayedWindowMessage = handleYuiGuideRelayedWindowMessage;
    rt.bindIcebreakerBridgeRuntime = bindIcebreakerBridgeRuntime;
}
